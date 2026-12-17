import json
import re
from datetime import date

from langchain_core.tools import tool

from core.permissions import can_access, can_any
from tools.hr_hub_documents_client import (
    COMPANY_DOCUMENT_KINDS,
    DOCUMENT_MEDIUMS,
    HrHubDocumentsClient,
)
from tools.leave_client import HrmsApiError

_ISO_DATE = re.compile(r"^\s*(\d{4})-(\d{1,2})-(\d{1,2})\s*$")
_DMY_DATE = re.compile(r"^\s*(\d{1,2})[/.\-](\d{1,2})(?:[/.\-](\d{2,4}))?\s*$")
_MANUAL_REF = re.compile(r"^[A-Za-z0-9.\-]{2,40}$")
_HR_HUB_OLD_ADD = re.compile(
    r"(?i)(?:"
    r"\b(?:i\s+)?want(?:\s+to)?\s+(?:add|create|apply)\s+(?:an?\s+|the\s+|new\s+)?old\s+documents?\b"
    r"|\b(?:add|create|apply)\s+(?:an?\s+|the\s+|new\s+)?old\s+documents?\b"
    r"|\bold\s+documents?\s+(?:add|create|apply)\b"
    r")"
)
_HR_HUB_PLAIN_ADD = re.compile(
    r"(?i)\b(?:i\s+)?(?:want(?:\s+to)?\s+)?(?:add|create|apply)\s+(?:an?\s+|the\s+|new\s+)?documents?\b"
)
_HR_HUB_GATE_YES = re.compile(r"^(?:yes|yeah|yep|haan|ha)\b[.!]*$", re.IGNORECASE)
_HR_HUB_GATE_NO = re.compile(r"^(?:no|nope|nah)\b[.!]*$", re.IGNORECASE)
_HR_HUB_NON_ADD = re.compile(
    r"(?i)\b(?:"
    r"(?:show|list|view|get)\s+(?:me\s+|my\s+|all\s+)*documents?"
    r"|delete\s+(?:all\s+)?documents?"
    r"|(?:update|edit)\s+\S+"
    r")\b"
)
_REF_ASK = (
    "Please provide the reference number for the old document "
    "(letters, numbers, dots, or hyphens; 2–40 characters)."
)
_GATE_ASK = (
    "Old document — Turn on to enter an existing reference number. "
    "Do you want to add an Old document? (yes / no)"
)
_DOC_PERM_DENY = (
    "You do not have permission to manage company documents."
)
_DOC_WRITE_INTENT = re.compile(
    r"(?i)\b(?:"
    r"(?:add|create|apply)\s+(?:an?\s+|the\s+|new\s+)?(?:old\s+)?documents?"
    r"|old\s+documents?\s+(?:add|create|apply)"
    r"|(?:update|edit)\s+(?:an?\s+|the\s+|this\s+)?(?:company\s+)?documents?"
    r"|delete\s+(?:all\s+)?(?:company\s+)?documents?"
    r")\b"
)


def prepare_hr_hub_document_add(session: dict, message: str) -> tuple[str | None, str]:
    """Remember Old yes/no for this add only.

    Returns (optional early reply, prompt note). Early reply is only the gate
    or the Ref No. ask — never an employee list. Later turns must not re-ask
    the gate and must not be told to re-list employees.
    """
    text = (message or "").strip()
    early = None
    access = session.get("access") or {}
    access_loaded = bool(session.get("access_loaded"))
    can_manage = (not access_loaded) or can_any(
        access,
        [
            ("documents", "manageCompanyDocuments"),
            ("adminPayroll", "viewPayroll"),
        ],
    )

    # No manage permission → deny add/update/delete immediately (EOM-style).
    # Do not open Old-document gate or collect fields.
    doc_followup = session.get("hr_hub_doc_old") in ("ask", True, False) and (
        _HR_HUB_GATE_YES.match(text) or _HR_HUB_GATE_NO.match(text)
    )
    if access_loaded and not can_manage and (_DOC_WRITE_INTENT.search(text) or doc_followup):
        session.pop("hr_hub_doc_old", None)
        return _DOC_PERM_DENY, ""

    if _HR_HUB_OLD_ADD.search(text):
        session["hr_hub_doc_old"] = True
        session.pop("hr_hub_eom_has_winner", None)
        session.pop("hr_hub_eom_period", None)
        session.pop("hr_hub_fa_active", None)
        session.pop("hr_hub_fa_step", None)
        session.pop("hr_hub_mf_active", None)
        session.pop("hr_hub_mf_step", None)
        session.pop("hr_hub_vc_active", None)
        session.pop("hr_hub_vc_step", None)
        early = _REF_ASK
    elif _HR_HUB_PLAIN_ADD.search(text):
        session["hr_hub_doc_old"] = "ask"
        session.pop("hr_hub_eom_has_winner", None)
        session.pop("hr_hub_eom_period", None)
        session.pop("hr_hub_fa_active", None)
        session.pop("hr_hub_fa_step", None)
        session.pop("hr_hub_mf_active", None)
        session.pop("hr_hub_mf_step", None)
        session.pop("hr_hub_vc_active", None)
        session.pop("hr_hub_vc_step", None)
        early = _GATE_ASK
    elif session.get("hr_hub_doc_old") == "ask" and _HR_HUB_GATE_YES.match(text):
        session["hr_hub_doc_old"] = True
        early = _REF_ASK
    elif session.get("hr_hub_doc_old") == "ask" and _HR_HUB_GATE_NO.match(text):
        session["hr_hub_doc_old"] = False
    elif _HR_HUB_NON_ADD.search(text):
        session.pop("hr_hub_doc_old", None)

    state = session.get("hr_hub_doc_old")
    if state is True:
        note = (
            "Old-document choice for THIS add is already YES. "
            "Do NOT ask 'Do you want to add an Old document?' again. "
            "Do NOT restart this add. If a name was already chosen, do NOT show "
            "the employee list again. Continue only the next missing field "
            "(Ref No. if missing, Creation Date if missing, employee list only if "
            "no name yet, then Document kind, Type, optional notes, then confirm). "
            "Never invent ids, names, kinds, or success."
        )
    elif state is False:
        note = (
            "Old-document choice for THIS add is already NO. "
            "Do NOT ask the Old-document yes/no question again. "
            "Do NOT collect Ref No. or Creation Date. "
            "If a name was already chosen, do NOT show the employee list again. "
            "Continue only the next missing field. Never invent ids, names, or success."
        )
    else:
        note = ""
    return early, note


def _as_text(payload) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str)


def _error_text(exc: HrmsApiError) -> str:
    return _as_text(
        {
            "success": False,
            "message": exc.message,
            "status_code": exc.status_code,
        }
    )


def _normalize_creation_date(value: str, today: date | None = None) -> str | None:
    text = " ".join(str(value or "").strip().split())
    if not text:
        return None
    ref = today or date.today()
    iso = _ISO_DATE.match(text)
    if iso:
        y, m, d = int(iso.group(1)), int(iso.group(2)), int(iso.group(3))
        try:
            return date(y, m, d).isoformat()
        except ValueError:
            return None
    dmy = _DMY_DATE.match(text)
    if dmy:
        d, m = int(dmy.group(1)), int(dmy.group(2))
        y_tok = dmy.group(3)
        if y_tok is None:
            y = ref.year
        elif len(y_tok) == 2:
            y = 2000 + int(y_tok)
        else:
            y = int(y_tok)
        try:
            return date(y, m, d).isoformat()
        except ValueError:
            return None
    return None


def _normalize_medium(value: str) -> str | None:
    text = " ".join(str(value or "").strip().split())
    if not text:
        return None
    low = text.lower().replace("_", " ")
    mapping = {
        "soft": "Soft",
        "soft copy": "Soft",
        "digital": "Soft",
        "physical": "Physical",
        "hard copy": "Physical",
        "hardcopy": "Physical",
        "both": "Both",
        "soft and physical": "Both",
    }
    if text in DOCUMENT_MEDIUMS:
        return text
    return mapping.get(low)


def _normalize_document_kind(value: str) -> str | None:
    text = " ".join(str(value or "").strip().split())
    if not text:
        return None
    for kind in COMPANY_DOCUMENT_KINDS:
        if kind.lower() == text.lower():
            return kind
    # Common UI aliases
    aliases = {
        "increment": "Increment Letter",
        "increment letter": "Increment Letter",
        "welcome": "Welcome letter",
        "offer": "Offer letter",
        "internship": "Internship Certificate",
        "salary hold": "Salary Hold Clause",
        "probation": "Probation confirmation letter",
        "experience": "Experience letter",
        "relieving": "Relieving letter",
        "exit clearance": "Exit Clearance & Confidentiality Declaration",
        "other": "Other",
    }
    return aliases.get(text.lower())


def _employee_name(emp) -> str:
    if not isinstance(emp, dict):
        return ""
    first = str(emp.get("firstName") or emp.get("first_name") or "").strip()
    last = str(emp.get("lastName") or emp.get("last_name") or "").strip()
    name = f"{first} {last}".strip()
    if name:
        return name
    return str(emp.get("name") or emp.get("personName") or "").strip()


def _slim_employee_row(item) -> dict:
    if not isinstance(item, dict):
        return {}
    eid = str(item.get("_id") or item.get("id") or "").strip()
    user = item.get("userId") if isinstance(item.get("userId"), dict) else {}
    code = (
        item.get("employeeId")
        or item.get("user_code")
        or user.get("user_code")
        or ""
    )
    return {
        "employee_id": eid,
        "name": _employee_name(item),
        "employee_code": str(code or "").strip() or None,
        "is_active": item.get("isActive") is not False,
    }


def _slim_document(item) -> dict:
    if not isinstance(item, dict):
        return item
    emp = item.get("employeeId")
    emp_id = ""
    emp_name = ""
    if isinstance(emp, dict):
        emp_id = str(emp.get("_id") or emp.get("id") or "").strip()
        emp_name = _employee_name(emp)
    elif emp:
        emp_id = str(emp).strip()
    row = {
        "id": str(item.get("_id") or item.get("id") or "").strip(),
        "referenceId": item.get("referenceId"),
        "documentKind": item.get("documentKind"),
        "customDocumentKind": item.get("customDocumentKind") or "",
        "medium": item.get("medium"),
        "notes": item.get("notes") or "",
        "creationDate": item.get("creationDate"),
        "createdAt": item.get("createdAt"),
        "isOldDocument": bool(item.get("isOldDocument")),
        "employee_id": emp_id or None,
        "employee_name": emp_name or item.get("personName") or None,
        "personName": item.get("personName") or "",
    }
    return row


def _extract_items(payload) -> list:
    if not isinstance(payload, dict):
        return []
    data = payload.get("data")
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("items", "employees", "user", "documents"):
            rows = data.get(key)
            if isinstance(rows, list):
                return rows
    if isinstance(payload.get("items"), list):
        return payload["items"]
    return []


def _slim_list_payload(payload, slim_fn):
    if not isinstance(payload, dict):
        return payload
    items = _extract_items(payload)
    slim_items = [slim_fn(x) for x in items if isinstance(x, dict)]
    out = {
        "success": payload.get("success"),
        "message": payload.get("message"),
        "data": {
            "items": slim_items,
            "total": len(slim_items),
            "count": len(slim_items),
        },
    }
    data = payload.get("data")
    if isinstance(data, dict):
        if "pagination" in data:
            out["data"]["pagination"] = data.get("pagination")
            pag = data.get("pagination") or {}
            if isinstance(pag, dict) and pag.get("total") is not None:
                out["data"]["total"] = pag.get("total")
        if "counts" in data:
            out["data"]["counts"] = data.get("counts")
        if data.get("total") is not None:
            out["data"]["total"] = data.get("total")
    return out


def _unwrap_data(payload):
    if not isinstance(payload, dict):
        return payload
    return payload.get("data", payload)


def build_hr_hub_documents_tools(token: str, session: dict) -> list:
    """HR Hub Documents tools gated by session access."""
    client = HrHubDocumentsClient(token)
    access = session.get("access") or {}
    access_loaded = bool(session.get("access_loaded"))

    def _allowed(module: str, permission: str) -> bool:
        if not access_loaded:
            return True
        return can_access(access, module, permission)

    def _can_view() -> bool:
        if not access_loaded:
            return True
        return can_any(
            access,
            [
                ("documents", "viewDocuments"),
                ("adminPayroll", "viewPayroll"),
            ],
        )

    def _can_manage() -> bool:
        if not access_loaded:
            return True
        return can_any(
            access,
            [
                ("documents", "manageCompanyDocuments"),
                ("adminPayroll", "viewPayroll"),
            ],
        )

    def _can_bulk() -> bool:
        if not access_loaded:
            return True
        return _allowed("documents", "deleteAllRecords")

    def _deny(action: str) -> str:
        return _as_text(
            {
                "success": False,
                "message": (
                    f"You do not have permission to {action}. "
                    "Do not retry this action."
                ),
            }
        )

    def _need_confirm() -> str | None:
        if session.get("allow_write"):
            return None
        return _as_text(
            {
                "success": False,
                "message": (
                    "User has not confirmed yet. "
                    "Show a short confirmation and wait for a clear yes. "
                    "Do not call this write tool again until the user says yes. "
                    "Do not invent success."
                ),
            }
        )

    tools = []

    if _can_view():

        @tool
        def list_document_kinds() -> str:
            """List HR Hub Document dropdown kinds (Agreement, NDA, …) and Type options.
            Call when creating/editing a document and the user has not named Document/Type yet,
            or to show the live catalog. Do not invent kinds. Other requires custom_document_kind.
            """
            if access_loaded and not _can_view():
                return _deny("view documents")
            return _as_text(
                {
                    "success": True,
                    "data": {
                        "document_kinds": list(COMPANY_DOCUMENT_KINDS),
                        "types_medium": list(DOCUMENT_MEDIUMS),
                        "notes": (
                            "Document = documentKind from document_kinds. "
                            "Type = Soft | Physical | Both. "
                            "If Document is Other, custom_document_kind is required."
                        ),
                    },
                }
            )

        @tool
        def search_employees_for_documents(
            search: str = "",
            page: int = 1,
            limit: int = 20,
        ) -> str:
            """List/search employees for HR Hub Documents Name field.
            Returns employee_id (Employee Mongo _id) — required on create/update.
            CRITICAL: after Old-document gate is answered (yes→Ref+Date first; no→skip Ref/Date),
            when no person named yet call with empty search FIRST and SHOW the live list.
            Never ask for a name without listing. Never invent employee_id. Never pick first row.
            """
            if access_loaded and not _can_view():
                return _deny("view documents")
            params = {
                "page": max(int(page or 1), 1),
                "limit": min(max(int(limit or 20), 1), 100),
                "status": "all",
                "searchBy": "name",
            }
            q = str(search or "").strip()
            if q:
                params["search"] = q
            try:
                payload = client.list_employees_for_documents(params)
            except HrmsApiError as exc:
                return _error_text(exc)
            slim = _slim_list_payload(payload, _slim_employee_row)
            items = []
            if isinstance(slim.get("data"), dict):
                items = [
                    row
                    for row in (slim["data"].get("items") or [])
                    if isinstance(row, dict) and row.get("employee_id")
                ]
                slim["data"]["items"] = items
                slim["data"]["count"] = len(items)
            if not q:
                slim["next_step"] = (
                    "SHOW this employee list once and ask which Name. Do not pick the first row. "
                    "After the user picks a Name, do NOT show this list again on later turns "
                    "(Document → Type → notes → confirm). Old=yes: Ref+Date must already be done "
                    "before this list; Old=no: no Ref/Date."
                )
            elif len(items) == 1:
                slim["next_step"] = (
                    "Employee resolved. Use this row's employee_id on create/update. "
                    "Continue collecting Document, Type, optional Notes, and old-document fields."
                )
            elif len(items) > 1:
                slim["next_step"] = (
                    "Multiple matches — ask which employee. Do not invent an id."
                )
            return _as_text(slim)

        @tool
        def list_company_documents(
            search: str = "",
            medium: str = "",
            tab: str = "",
            page: int = 1,
            limit: int = 20,
        ) -> str:
            """List HR Hub company registry documents.
            search: optional text. medium: Soft|Physical|Both|all.
            tab: optional category tab (agreement, nda, increment, salary hold clause, all).
            Call AGAIN for every list question; reply ONLY from latest result. Never invent rows.
            Use before edit/delete to get document id.
            """
            if access_loaded and not _can_view():
                return _deny("view documents")
            params: dict = {
                "page": max(int(page or 1), 1),
                "limit": min(max(int(limit or 20), 1), 100),
            }
            if search and str(search).strip():
                params["search"] = str(search).strip()
            med = _normalize_medium(medium) if str(medium or "").strip() else None
            if med:
                params["medium"] = med
            tab_text = " ".join(str(tab or "").strip().lower().split())
            if tab_text and tab_text not in ("all", ""):
                params["tab"] = tab_text
            try:
                payload = client.list_documents(params)
                slim = _slim_list_payload(payload, _slim_document)
                if isinstance(slim, dict):
                    slim["freshness"] = (
                        "LIVE_FROM_HRMS — reply only from this result"
                    )
                return _as_text(slim)
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def get_company_document(document_id: str) -> str:
            """Get one HR Hub company document by id from the latest list.
            Never invent document_id.
            """
            if access_loaded and not _can_view():
                return _deny("view documents")
            oid = str(document_id or "").strip()
            if not oid:
                return _as_text(
                    {"success": False, "message": "document_id is required from the latest list."}
                )
            try:
                payload = client.get_document(oid)
                data = _unwrap_data(payload)
                return _as_text(
                    {
                        "success": payload.get("success") if isinstance(payload, dict) else True,
                        "message": payload.get("message") if isinstance(payload, dict) else None,
                        "data": _slim_document(data) if isinstance(data, dict) else data,
                    }
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.extend(
            [
                list_document_kinds,
                search_employees_for_documents,
                list_company_documents,
                get_company_document,
            ]
        )

    if _can_manage():

        @tool
        def create_company_document(
            employee_id: str,
            document_kind: str,
            medium: str,
            notes: str = "",
            is_old_document: bool = False,
            reference_id: str = "",
            creation_date: str = "",
            custom_document_kind: str = "",
        ) -> str:
            """Create an HR Hub company registry document (Add document).
            Flow: Old yes/no gate first. Old=yes → reference_id + creation_date BEFORE Name list,
            then employee_id from live search_employees_for_documents, document_kind, medium,
            optional notes. Old=no → no Ref/Date; Name list first.
            employee_id: Employee Mongo _id from search_employees_for_documents.
            document_kind: catalog value; for Other pass document_kind='Other' +
            custom_document_kind. medium: Soft|Physical|Both. notes optional.
            is_old_document True only for Old=yes (then Ref+Date required; natural dates OK).
            If False: omit Ref/Date (HRMS auto referenceId). Confirm before calling. Never invent.
            """
            if access_loaded and not _can_manage():
                return _deny("create documents")
            blocked = _need_confirm()
            if blocked:
                return blocked
            eid = str(employee_id or "").strip()
            if not eid:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "employee_id is required from search_employees_for_documents."
                        ),
                    }
                )
            raw_kind = " ".join(str(document_kind or "").split())
            custom = " ".join(str(custom_document_kind or "").split())
            kind = _normalize_document_kind(raw_kind)
            # Other + custom: agent may pass the custom label as document_kind by mistake.
            # Never invent denial — map free-text kind → Other + customDocumentKind.
            if not kind:
                if custom or (raw_kind and raw_kind.lower() != "other"):
                    kind = "Other"
                    if not custom and raw_kind and raw_kind.lower() != "other":
                        custom = raw_kind
                else:
                    return _as_text(
                        {
                            "success": False,
                            "message": (
                                "Invalid Document kind. Call list_document_kinds and use an "
                                "exact catalog value (or Other + custom_document_kind)."
                            ),
                        }
                    )
            med = _normalize_medium(medium)
            if not med:
                return _as_text(
                    {
                        "success": False,
                        "message": "Type must be Soft, Physical, or Both.",
                    }
                )
            if kind == "Other" and not custom:
                return _as_text(
                    {
                        "success": False,
                        "message": "custom_document_kind is required when Document is Other.",
                    }
                )
            payload = {
                "employeeId": eid,
                "personName": "",
                "documentKind": kind,
                "medium": med,
                "notes": " ".join(str(notes or "").split()),
                "customDocumentKind": custom if kind == "Other" else "",
            }
            if is_old_document:
                ref = str(reference_id or "").strip()
                if not ref or not _MANUAL_REF.match(ref):
                    return _as_text(
                        {
                            "success": False,
                            "message": (
                                "Old document requires Ref No. (letters, numbers, dots, "
                                "hyphens; 2-40 chars)."
                            ),
                        }
                    )
                cdate = _normalize_creation_date(creation_date)
                if not cdate:
                    return _as_text(
                        {
                            "success": False,
                            "message": (
                                "Old document requires Creation Date. Accepted examples: "
                                "2026-12-02, 2/12, 02/12/2026, 2/12/26 (day/month[/year]). "
                                "Pass the user's date as given — do not invent a format error."
                            ),
                        }
                    )
                payload["isOldDocument"] = True
                payload["referenceId"] = ref
                payload["creationDate"] = cdate
            try:
                result = client.create_document(payload)
                data = _unwrap_data(result)
                return _as_text(
                    {
                        "success": result.get("success") if isinstance(result, dict) else True,
                        "message": result.get("message") if isinstance(result, dict) else None,
                        "data": _slim_document(data) if isinstance(data, dict) else data,
                        "action": "create",
                    }
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def update_company_document(
            document_id: str,
            employee_id: str,
            document_kind: str,
            medium: str,
            notes: str = "",
            custom_document_kind: str = "",
            creation_date: str = "",
        ) -> str:
            """Update/edit an HR Hub company document by Mongo id from the latest list.
            Call only after the user named the new value. If they only said update and did
            not say kind, type, or notes, do not call this — ask what to change first.
            If they said only type, they must pick Soft, Physical, or Both; do not resend
            the current type as the change.
            document_id: Mongo id from list/get (NOT Ref No.). Map Ref → id before calling.
            employee_id, document_kind, medium required (same rules as create).
            notes: omitted/empty PRESERVES current HRMS notes (no wipe on type/kind-only updates).
            For Other: pass custom_document_kind from existing row if unchanged.
            creation_date: optional. If omitted on an old document, this tool PRESERVES the
            existing creationDate from HRMS (BE requires it — do not force the user to re-enter
            date for a type-only/kind-only update). Pass a new date only when the user changes it.
            Requires confirmation. Never invent document_id or dates.
            """
            if access_loaded and not _can_manage():
                return _deny("update documents")
            blocked = _need_confirm()
            if blocked:
                return blocked
            oid = str(document_id or "").strip()
            eid = str(employee_id or "").strip()
            if not oid or not eid:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "document_id (from latest list) and employee_id "
                            "(from search_employees_for_documents) are required."
                        ),
                    }
                )
            raw_kind = " ".join(str(document_kind or "").split())
            custom = " ".join(str(custom_document_kind or "").split())
            kind = _normalize_document_kind(raw_kind)
            if not kind:
                if custom or (raw_kind and raw_kind.lower() != "other"):
                    kind = "Other"
                    if not custom and raw_kind and raw_kind.lower() != "other":
                        custom = raw_kind
            med = _normalize_medium(medium)
            if not kind or not med:
                return _as_text(
                    {
                        "success": False,
                        "message": "Valid document_kind and medium (Soft/Physical/Both) required.",
                    }
                )
            # Load existing row so empty notes / missing custom do not wipe live values.
            existing_row = {}
            try:
                existing_payload = client.get_document(oid)
                existing_data = _unwrap_data(existing_payload)
                if isinstance(existing_data, dict):
                    existing_row = existing_data
            except HrmsApiError:
                existing_row = {}
            notes_text = " ".join(str(notes or "").split())
            if not notes_text:
                notes_text = str(existing_row.get("notes") or "").strip()
            if kind == "Other" and not custom:
                custom = str(
                    existing_row.get("customDocumentKind")
                    or existing_row.get("custom_document_kind")
                    or ""
                ).strip()
            if kind == "Other" and not custom:
                return _as_text(
                    {
                        "success": False,
                        "message": "custom_document_kind is required when Document is Other.",
                    }
                )
            payload = {
                "employeeId": eid,
                "personName": "",
                "documentKind": kind,
                "medium": med,
                "notes": notes_text,
                "customDocumentKind": custom if kind == "Other" else "",
            }
            # Old documents: BE requires creationDate on update. Preserve live value when
            # the user did not change the date (type/kind/notes-only updates).
            cdate = ""
            if str(creation_date or "").strip():
                cdate = _normalize_creation_date(creation_date) or ""
                if not cdate:
                    return _as_text(
                        {
                            "success": False,
                            "message": (
                                "creation_date is invalid. Use e.g. 2026-12-02, 2/12, "
                                "or 02/12/2026."
                            ),
                        }
                    )
            else:
                raw_existing_date = (
                    existing_row.get("creationDate")
                    or existing_row.get("creation_date")
                    or ""
                )
                if raw_existing_date:
                    existing_text = str(raw_existing_date).strip()
                    if "T" in existing_text:
                        existing_text = existing_text.split("T", 1)[0]
                    cdate = _normalize_creation_date(existing_text) or ""
            if cdate:
                payload["creationDate"] = cdate
            try:
                result = client.update_document(oid, payload)
                data = _unwrap_data(result)
                return _as_text(
                    {
                        "success": result.get("success") if isinstance(result, dict) else True,
                        "message": result.get("message") if isinstance(result, dict) else None,
                        "data": _slim_document(data) if isinstance(data, dict) else data,
                        "action": "update",
                    }
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def delete_company_document(document_id: str) -> str:
            """Delete one HR Hub company document by Mongo id from the latest list.
            document_id: Mongo id from list_company_documents (NOT Ref No.).
            Requires confirmation. Never invent id.
            """
            if access_loaded and not _can_manage():
                return _deny("delete documents")
            blocked = _need_confirm()
            if blocked:
                return blocked
            oid = str(document_id or "").strip()
            if not oid:
                return _as_text(
                    {"success": False, "message": "document_id is required from the latest list."}
                )
            try:
                result = client.delete_document(oid)
                return _as_text(
                    {
                        "success": result.get("success") if isinstance(result, dict) else True,
                        "message": result.get("message") if isinstance(result, dict) else "Deleted",
                        "data": {"id": oid},
                        "action": "delete",
                    }
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.extend(
            [
                create_company_document,
                update_company_document,
                delete_company_document,
            ]
        )

    if _can_bulk():

        @tool
        def bulk_delete_company_documents(document_ids: str) -> str:
            """Delete All / bulk-delete HR Hub documents.
            document_ids: comma-separated Mongo ids ONLY from list_company_documents
            called THIS turn for the asked filter (data.items[].id). Confirm that
            latest count first. Never invent ids. Never reuse an older chat list.
            """
            if access_loaded and not _allowed("documents", "deleteAllRecords"):
                return _deny("bulk delete documents")
            blocked = _need_confirm()
            if blocked:
                return blocked
            raw = str(document_ids or "").strip()
            ids = [part.strip() for part in re.split(r"[,;\s]+", raw) if part.strip()]
            if not ids:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "document_ids required from the latest list_company_documents. "
                            "Never invent ids."
                        ),
                    }
                )
            try:
                result = client.bulk_delete(ids)
                return _as_text(
                    {
                        "success": result.get("success") if isinstance(result, dict) else True,
                        "message": result.get("message") if isinstance(result, dict) else None,
                        "data": result.get("data") if isinstance(result, dict) else {"ids": ids},
                        "action": "bulk_delete",
                        "id_count": len(ids),
                    }
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.append(bulk_delete_company_documents)

    return tools
