import json
import re

from langchain_core.tools import tool

from agent.state import is_confirmation_message
from core.permissions import can_access
from tools.hr_hub_vehicle_cards_client import (
    VEHICLE_CARD_STATUSES,
    VEHICLE_CARD_TYPES,
    HrHubVehicleCardsClient,
)
from tools.leave_client import HrmsApiError

_VC_WRITE_INTENT = re.compile(
    r"(?i)\b(?:"
    r"(?:add|create|apply)\s+(?:an?\s+|the\s+|new\s+)?(?:(?:car|bike|vehicle)\s+)?cards?"
    r"|(?:update|edit)\s+(?:an?\s+|the\s+|this\s+)?(?:(?:car|bike|vehicle)\s+)?cards?"
    r"|delete\s+(?:an?\s+|the\s+|this\s+)?(?:(?:car|bike|vehicle)\s+)?cards?"
    r")\b"
)
_VC_ADD_START = re.compile(
    r"(?i)\b(?:add|create|apply)\s+(?:an?\s+|the\s+|new\s+)?"
    r"(?:(?:car|bike|vehicle)\s+)?cards?\b"
)
_VC_LIST_INTENT = re.compile(
    r"(?i)\b(?:show|list|view|get)\b.{0,40}\b(?:(?:car|bike|vehicle)\s+)?cards?\b"
)
_VC_OWN_LIST = re.compile(
    r"(?i)\b(?:my|own|mine)\b.{0,40}\b(?:(?:car|bike|vehicle)\s+)?cards?\b"
)
_VC_ALL_LIST = re.compile(
    r"(?i)\b(?:all|every|entire)\b.{0,40}\b(?:(?:car|bike|vehicle)\s+)?cards?\b"
    r"|\b(?:(?:car|bike|vehicle)\s+)?cards?\b.{0,20}\b(?:all|every)\b"
)
_PERM_DENY = "You do not have permission to manage Vehicle Cards."
_VC_SKIP = re.compile(
    r"(?i)^(skip|no|none|n/?a|nil|pass|not\s+now|unallocated|no\s+employee|-|\.|blank|empty)\.?$"
)
_EMP_FILLER = re.compile(
    r"(?i)^(for|to|with|of|employee|name|the|a|an)\s+"
)
_VEHICLE_NUMBER_RE = re.compile(
    r"^(?:[A-Z]{2}[ -]?\d{1,2}[ -]?[A-Z]{1,3}[ -]?(?!0{1,4}$)\d{1,4}"
    r"|\d{2}[ -]?BH[ -]?(?!0000)\d{4}[ -]?[A-HJ-NP-Z]{1,2})$",
    re.IGNORECASE,
)
_VC_SESSION_KEYS = (
    "hr_hub_vc_active",
    "hr_hub_vc_step",
    "hr_hub_vc_type",
    "hr_hub_vc_employee_id",
    "hr_hub_vc_employee_label",
    "hr_hub_vc_card_number",
    "hr_hub_vc_vehicle_number",
    "hr_hub_vc_price",
    "hr_hub_vc_status",
    "hr_hub_vc_notes",
    "hr_hub_vc_need_employee_list",
)


def _clear_vc_add_state(session: dict) -> None:
    for key in _VC_SESSION_KEYS:
        session.pop(key, None)


def _fa_is_skip(text: str) -> bool:
    return bool(_VC_SKIP.match((text or "").strip()))


def _normalize_employee_query(text: str) -> str:
    """Strip fillers like 'for' / 'to' so 'For jay' → 'jay' (Docs/EOM-style match)."""
    value = " ".join(str(text or "").split())
    while value:
        nxt = _EMP_FILLER.sub("", value).strip()
        if nxt == value:
            break
        value = nxt
    return value


def _canon_type(value: str) -> str | None:
    low = " ".join(str(value or "").strip().split()).lower()
    for item in VEHICLE_CARD_TYPES:
        if item.lower() == low:
            return item
    return None


def _named_type(text: str) -> str | None:
    named = re.search(r"(?i)\b(?:vehicle\s+)?type\s*(?:is|:|=)?\s*(car|bike)\b", text or "")
    if named:
        return _canon_type(named.group(1))
    only = re.match(r"(?i)^(car|bike)\b[.!]*$", (text or "").strip())
    if only:
        return _canon_type(only.group(1))
    # "add bike card" / "add car vehicle card"
    embedded = re.search(
        r"(?i)\b(?:add|create|apply)\b.{0,40}\b(car|bike)\b.{0,20}\bcards?\b",
        text or "",
    )
    if embedded:
        return _canon_type(embedded.group(1))
    embedded2 = re.search(r"(?i)\b(car|bike)\s+cards?\b", text or "")
    if embedded2:
        return _canon_type(embedded2.group(1))
    return None


def _canon_status(value: str) -> str | None:
    low = " ".join(str(value or "").strip().split()).lower()
    for item in VEHICLE_CARD_STATUSES:
        if item.lower() == low:
            return item
    return None


def _ask_type() -> str:
    options = "\n".join(f"- {item}" for item in VEHICLE_CARD_TYPES)
    return (
        "Let's start adding the vehicle card.\n\n"
        "Please select the **Vehicle Type**:\n\n"
        f"{options}"
    )


def _ask_employee() -> str:
    return (
        "Please select an **Employee** for this card (or reply **skip** for unallocated).\n"
        "Use the live employee list from the tool — never invent names."
    )


def _ask_card_number() -> str:
    return "Please provide the **Card Number**."


def _ask_vehicle_number() -> str:
    return (
        "Optional: provide the **Vehicle Number** "
        "(e.g. GJ01AB1234 or 22BH1234AA), or reply **skip**."
    )


def _ask_price() -> str:
    return "Please provide the **Price (INR)** (number, 0 or more)."


def _ask_status() -> str:
    options = "\n".join(f"- {item}" for item in VEHICLE_CARD_STATUSES)
    return f"Please select the **Status**:\n\n{options}"


def _ask_notes() -> str:
    return "Optional: provide **Notes**, or reply **skip**."


def _vc_summary(session: dict) -> str:
    emp = session.get("hr_hub_vc_employee_label") or "Unallocated"
    vnum = session.get("hr_hub_vc_vehicle_number") or "(none)"
    notes = session.get("hr_hub_vc_notes") or "(none)"
    return (
        "Please confirm adding this vehicle card with these exact details "
        "(do not invent missing values):\n\n"
        f"- **Vehicle Type:** {session.get('hr_hub_vc_type') or ''}\n"
        f"- **Employee:** {emp}\n"
        f"- **Card Number:** {session.get('hr_hub_vc_card_number') or ''}\n"
        f"- **Vehicle Number:** {vnum}\n"
        f"- **Price (INR):** {session.get('hr_hub_vc_price')}\n"
        f"- **Status:** {session.get('hr_hub_vc_status') or ''}\n"
        f"- **Notes:** {notes}\n\n"
        'Reply with "yes" to proceed.'
    )


def _vc_step_note(session: dict) -> str:
    step = session.get("hr_hub_vc_step") or "type"
    locked = (
        f"Collected so far — type={session.get('hr_hub_vc_type')!r}, "
        f"employee={session.get('hr_hub_vc_employee_label')!r}, "
        f"card={session.get('hr_hub_vc_card_number')!r}, "
        f"vehicle={session.get('hr_hub_vc_vehicle_number')!r}, "
        f"price={session.get('hr_hub_vc_price')!r}, "
        f"status={session.get('hr_hub_vc_status')!r}. "
    )
    ban = (
        "NEVER invent employee ids, card numbers, prices, types, or statuses. "
        "NEVER confirm or call create_vehicle_card until step is ready and the user says yes. "
        "There is NO Delete All for Vehicle Cards."
    )
    if step == "ready":
        return (
            "Vehicle Card ADD is READY for confirm only. "
            + locked
            + "On yes, call create_vehicle_card with EXACTLY these session values. "
            "Say created ONLY if create_vehicle_card returns success true. "
            + ban
        )
    if step == "employee":
        return (
            "Vehicle Card ADD hard-step. Current step=employee. "
            "IMMEDIATELY call list_vehicle_card_employees and SHOW the full live list. "
            "Ask which employee, or skip for unallocated. Do NOT invent names/ids. "
            "If type is already set, do NOT ask Vehicle Type again. "
            + locked
            + ban
        )
    next_map = {
        "type": "Vehicle Type (Car / Bike)",
        "card_number": "Card Number",
        "vehicle_number": "optional Vehicle Number (or skip)",
        "price": "Price (INR)",
        "status": "Status (Active / Lost / Archive)",
        "notes": "optional Notes (or skip)",
    }
    nxt = next_map.get(step, step)
    type_lock = ""
    if session.get("hr_hub_vc_type"):
        type_lock = (
            f"Vehicle Type is already {session.get('hr_hub_vc_type')}. "
            "Do NOT ask Vehicle Type again. "
        )
    return (
        f"Vehicle Card ADD hard-step in progress. Current step={step}. "
        f"Ask ONLY the next field: {nxt}. Do not skip ahead. "
        + type_lock
        + locked
        + ban
    )


def _advance_after_type(session: dict) -> tuple[str | None, str]:
    session["hr_hub_vc_step"] = "employee"
    session["hr_hub_vc_need_employee_list"] = True
    # Let the model run so it can call list_vehicle_card_employees this turn.
    return None, _vc_step_note(session)


def prepare_hr_hub_vehicle_card_add(session: dict, message: str) -> tuple[str | None, str]:
    """Hard-step Vehicle Card add; early deny without manage permission."""
    text = (message or "").strip()
    access = session.get("access") or {}
    access_loaded = bool(session.get("access_loaded"))
    can_vc = (not access_loaded) or can_access(
        access, "vehicleCard", "manageVehicleCards"
    )

    vc_followup = bool(session.get("hr_hub_vc_active"))
    if access_loaded and not can_vc and (_VC_WRITE_INTENT.search(text) or vc_followup):
        _clear_vc_add_state(session)
        return _PERM_DENY, ""

    # No manage: Profile Other "Your Vehicle Cards" uses /own (auth only).
    if access_loaded and not can_vc and _VC_LIST_INTENT.search(text):
        _clear_vc_add_state(session)
        if _VC_ALL_LIST.search(text):
            return "You do not have permission to view all vehicle cards.", ""
        return None, (
            "Vehicle Cards OWN list this turn (no manage permission): call "
            "list_own_vehicle_cards. Reply ONLY from that latest data.items "
            "(Card No., Type, Vehicle Number, Price, Status). If empty, say no cards. "
            "Never invent rows. Do not call list_vehicle_cards."
        )

    if _VC_LIST_INTENT.search(text):
        _clear_vc_add_state(session)
        if _VC_OWN_LIST.search(text):
            return None, (
                "Vehicle Cards OWN list this turn: call list_own_vehicle_cards. "
                "Reply ONLY from that latest data.items. If empty, say no cards. "
                "Never invent rows."
            )
        return None, (
            "Vehicle Cards LIST this turn: call list_vehicle_cards with all=true and empty "
            "filters unless the user named type/search/status. Reply ONLY from that latest "
            "data.items. If empty, say no records. Never invent rows."
        )

    if re.search(
        r"(?i)\b(?:show|list|view|get|add|create|apply)\s+(?:me\s+|my\s+|all\s+|an?\s+|the\s+|new\s+)*"
        r"(?:documents?|employee\s+of\s+(?:the\s+)?month|eom|fun\s+activit(?:y|ies)|message\s+formats?)\b",
        text,
    ):
        _clear_vc_add_state(session)
        return None, ""

    if not re.search(r"(?i)\b(?:vehicle\s+)?cards?\b", text):
        if not session.get("hr_hub_vc_active"):
            return None, ""

    if _VC_ADD_START.search(text):
        _clear_vc_add_state(session)
        session["hr_hub_vc_active"] = True
        session["hr_hub_vc_status"] = "Active"
        session["hr_hub_vc_notes"] = ""
        session["hr_hub_vc_vehicle_number"] = ""
        session.pop("hr_hub_doc_old", None)
        session.pop("hr_hub_eom_has_winner", None)
        session.pop("hr_hub_eom_period", None)
        session.pop("hr_hub_fa_active", None)
        session.pop("hr_hub_fa_step", None)
        session.pop("hr_hub_mf_active", None)
        session.pop("hr_hub_mf_step", None)
        named = _named_type(text)
        if named:
            session["hr_hub_vc_type"] = named
            return _advance_after_type(session)
        session["hr_hub_vc_step"] = "type"
        return _ask_type(), _vc_step_note(session)

    if not session.get("hr_hub_vc_active"):
        return None, ""

    step = session.get("hr_hub_vc_step") or "type"

    if is_confirmation_message(text) and step != "ready":
        ask = {
            "type": _ask_type(),
            "employee": _ask_employee(),
            "card_number": _ask_card_number(),
            "vehicle_number": _ask_vehicle_number(),
            "price": _ask_price(),
            "status": _ask_status(),
            "notes": _ask_notes(),
        }.get(step, _ask_type())
        return (
            "Vehicle Card add is not complete yet — do not confirm.\n\n" + ask,
            _vc_step_note(session),
        )

    if step == "type":
        named = _named_type(text) or _canon_type(text)
        if not named:
            return (
                "Please choose Car or Bike.\n\n" + _ask_type(),
                _vc_step_note(session),
            )
        session["hr_hub_vc_type"] = named
        return _advance_after_type(session)

    if step == "employee":
        if _fa_is_skip(text):
            session["hr_hub_vc_employee_id"] = None
            session["hr_hub_vc_employee_label"] = "Unallocated"
            session.pop("hr_hub_vc_need_employee_list", None)
            session["hr_hub_vc_step"] = "card_number"
            return _ask_card_number(), _vc_step_note(session)
        # Accept "Name (CODE)" / "Jay" / "For jay" / 24-hex id — resolve at create time.
        label = _normalize_employee_query(text)
        if not label:
            return None, _vc_step_note(session)
        oid = re.fullmatch(r"[0-9a-fA-F]{24}", label)
        if oid:
            session["hr_hub_vc_employee_id"] = label
            session["hr_hub_vc_employee_label"] = label
        else:
            session.pop("hr_hub_vc_employee_id", None)
            session["hr_hub_vc_employee_label"] = label
        session.pop("hr_hub_vc_need_employee_list", None)
        session["hr_hub_vc_step"] = "card_number"
        return _ask_card_number(), _vc_step_note(session)

    if step == "card_number":
        card = " ".join(text.split())
        if not card:
            return _ask_card_number(), _vc_step_note(session)
        if len(card) > 100:
            return (
                "Card Number max 100 characters.\n\n" + _ask_card_number(),
                _vc_step_note(session),
            )
        session["hr_hub_vc_card_number"] = card[:100]
        session["hr_hub_vc_step"] = "vehicle_number"
        return _ask_vehicle_number(), _vc_step_note(session)

    if step == "vehicle_number":
        if _fa_is_skip(text):
            session["hr_hub_vc_vehicle_number"] = ""
        else:
            raw = " ".join(text.split()).upper()
            if not _VEHICLE_NUMBER_RE.match(raw):
                return (
                    "Enter a valid vehicle number (e.g. GJ01AB1234 or 22BH1234AA), or reply skip.\n\n"
                    + _ask_vehicle_number(),
                    _vc_step_note(session),
                )
            session["hr_hub_vc_vehicle_number"] = raw[:50]
        session["hr_hub_vc_step"] = "price"
        return _ask_price(), _vc_step_note(session)

    if step == "price":
        labeled = re.search(
            r"(?i)(?:price|inr|rs\.?|₹)\s*(?:is|:|=)?\s*([0-9]+(?:\.[0-9]+)?)",
            text or "",
        )
        raw = labeled.group(1) if labeled else text
        try:
            price = float(str(raw).strip().replace(",", "").replace("₹", ""))
        except (TypeError, ValueError):
            price = None
        if price is None or price < 0:
            return (
                "Price must be a number of 0 or more.\n\n" + _ask_price(),
                _vc_step_note(session),
            )
        session["hr_hub_vc_price"] = round(price, 2)
        session["hr_hub_vc_step"] = "status"
        return _ask_status(), _vc_step_note(session)

    if step == "status":
        status = _canon_status(text)
        if not status:
            return (
                "Please choose Active, Lost, or Archive.\n\n" + _ask_status(),
                _vc_step_note(session),
            )
        session["hr_hub_vc_status"] = status
        session["hr_hub_vc_step"] = "notes"
        return _ask_notes(), _vc_step_note(session)

    if step == "notes":
        if _fa_is_skip(text):
            session["hr_hub_vc_notes"] = ""
        else:
            notes = " ".join(text.split())
            if len(notes) > 1000:
                return (
                    "Notes max 1000 characters.\n\n" + _ask_notes(),
                    _vc_step_note(session),
                )
            session["hr_hub_vc_notes"] = notes
        session["hr_hub_vc_step"] = "ready"
        return _vc_summary(session), _vc_step_note(session)

    if is_confirmation_message(text):
        return None, _vc_step_note(session)
    return _vc_summary(session), _vc_step_note(session)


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


def _unwrap_data(payload):
    if not isinstance(payload, dict):
        return payload
    return payload.get("data", payload)


def _slim_employee(row: dict) -> dict:
    if not isinstance(row, dict):
        return {}
    rid = row.get("_id") or row.get("id")
    name = row.get("name") or ""
    if not name:
        first = row.get("firstName") or row.get("first_name") or ""
        last = row.get("lastName") or row.get("last_name") or ""
        name = " ".join(str(x).strip() for x in (first, last) if x).strip()
    out = {
        "id": str(rid) if rid else None,
        "name": name or None,
        "user_code": row.get("userCode") or row.get("user_code"),
        "employee_id_logical": row.get("employeeIdLogical") or row.get("employee_id_logical"),
    }
    return {k: v for k, v in out.items() if v is not None and v != ""}


def _slim_vehicle_card(row: dict) -> dict:
    if not isinstance(row, dict):
        return {}
    rid = row.get("id") or row.get("_id")
    emp = row.get("employee") if isinstance(row.get("employee"), dict) else {}
    out = {
        "id": str(rid) if rid else None,
        "employee_id": (
            str(row.get("employeeId") or row.get("employee_id"))
            if (row.get("employeeId") or row.get("employee_id"))
            else None
        ),
        "employee_name": emp.get("name") if emp else None,
        "employee_user_code": emp.get("userCode") if emp else None,
        "vehicle_number": row.get("vehicleNumber") or row.get("vehicle_number") or "",
        "type": row.get("type"),
        "card_number": row.get("cardNumber") or row.get("card_number"),
        "price": row.get("price"),
        "status": row.get("status"),
        "notes": row.get("notes") or "",
    }
    return {k: v for k, v in out.items() if v is not None}


def _extract_items(payload) -> list:
    data = _unwrap_data(payload)
    if isinstance(data, list):
        return data
    if not isinstance(data, dict):
        return []
    for key in ("items", "records"):
        val = data.get(key)
        if isinstance(val, list):
            return val
    return []


def _slim_list_payload(payload) -> dict:
    data = _unwrap_data(payload)
    items_raw = _extract_items(payload)
    items = [_slim_vehicle_card(row) for row in items_raw if isinstance(row, dict)]
    items = [row for row in items if row]
    out = {
        "success": True if not isinstance(payload, dict) else bool(payload.get("success", True)),
        "data": {
            "items": items,
            "count": len(items),
        },
    }
    if isinstance(data, dict):
        for key in ("total", "page", "pageSize"):
            if key in data:
                out["data"][key] = data.get(key)
    if isinstance(payload, dict) and payload.get("message"):
        out["message"] = payload.get("message")
    return out


def _parse_price(value) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "").replace("₹", "").replace("INR", "").strip()
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def _build_payload(
    *,
    vehicle_type: str,
    card_number: str,
    price,
    employee_id: str | None = None,
    vehicle_number: str = "",
    status: str = "Active",
    notes: str = "",
) -> tuple[dict | None, str | None]:
    vtype = _canon_type(vehicle_type)
    if not vtype:
        return None, "type must be Car or Bike."
    card = " ".join(str(card_number or "").split())
    if not card:
        return None, "cardNumber is required."
    if len(card) > 100:
        return None, "cardNumber max 100 characters."
    price_n = _parse_price(price)
    if price_n is None or price_n < 0:
        return None, "price must be a number >= 0."
    status_v = _canon_status(status) or "Active"
    vnum = " ".join(str(vehicle_number or "").split()).upper()
    if vnum and not _VEHICLE_NUMBER_RE.match(vnum):
        return None, "Enter a valid vehicle number (e.g. GJ01AB1234 or 22BH1234AA)."
    notes_t = " ".join(str(notes or "").split())
    if len(notes_t) > 1000:
        return None, "notes max 1000 characters."
    emp = None
    if employee_id is not None and str(employee_id).strip():
        emp = str(employee_id).strip()
        if not re.fullmatch(r"[0-9a-fA-F]{24}", emp):
            return None, "employeeId must be a 24-hex Mongo id or empty/unallocated."
    return {
        "type": vtype,
        "cardNumber": card[:100],
        "price": round(float(price_n), 2),
        "employeeId": emp,
        "vehicleNumber": vnum[:50] if vnum else "",
        "status": status_v,
        "notes": notes_t,
    }, None


def build_hr_hub_vehicle_cards_tools(token: str, session: dict) -> list:
    """HR Hub Vehicle Cards tools gated by session access."""
    client = HrHubVehicleCardsClient(token)
    access = session.get("access") or {}
    access_loaded = bool(session.get("access_loaded"))

    def _can_manage() -> bool:
        if not access_loaded:
            return True
        return can_access(access, "vehicleCard", "manageVehicleCards")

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

    def _resolve_employee_id(label_or_id: str | None) -> tuple[str | None, str | None]:
        raw = _normalize_employee_query(label_or_id or "")
        if not raw or raw.lower() in ("unallocated", "none", "skip", "n/a"):
            return None, None
        if re.fullmatch(r"[0-9a-fA-F]{24}", raw):
            return raw, None
        try:
            payload = client.list_employees()
            data = _unwrap_data(payload)
            rows = data if isinstance(data, list) else []
            employees = [_slim_employee(r) for r in rows if isinstance(r, dict)]
        except HrmsApiError as exc:
            return None, exc.message
        low = raw.lower()
        q_tokens = [t for t in re.split(r"\s+", low) if t]

        def _label(emp: dict) -> str:
            name = str(emp.get("name") or "").strip()
            code = str(emp.get("user_code") or "").strip()
            return f"{name} ({code})" if code else name

        # 1) Exact name / code / "Name (CODE)"
        matches = []
        for emp in employees:
            name = str(emp.get("name") or "").strip()
            code = str(emp.get("user_code") or "").strip()
            if low in {name.lower(), code.lower(), _label(emp).lower()}:
                matches.append(emp)
        # 2) Partial / token match (Docs-style): "jay" → "Jay K", "for jay" already normalized
        if not matches:
            for emp in employees:
                name = str(emp.get("name") or "").strip().lower()
                code = str(emp.get("user_code") or "").strip().lower()
                name_tokens = [t for t in re.split(r"\s+", name) if t]
                if low in name or (code and low == code):
                    matches.append(emp)
                    continue
                if q_tokens and all(
                    any(tok == qt or tok.startswith(qt) or qt in tok for tok in name_tokens)
                    for qt in q_tokens
                ):
                    matches.append(emp)
        # Dedupe by id
        seen = set()
        uniq = []
        for emp in matches:
            eid = emp.get("id")
            if eid and eid not in seen:
                seen.add(eid)
                uniq.append(emp)
        matches = uniq
        if len(matches) == 1:
            return matches[0].get("id"), None
        if not matches:
            return None, (
                f"No employee matched {raw!r}. Call list_vehicle_card_employees and ask again."
            )
        opts = ", ".join(
            f"{e.get('name')} ({e.get('user_code') or e.get('id')})" for e in matches[:8]
        )
        return None, f"Multiple employees matched {raw!r}: {opts}. Ask which one."

    tools = []

    # /own is auth-only (Profile → Other → Your Vehicle Cards). No manage required.
    @tool
    def list_own_vehicle_cards() -> str:
        """List the logged-in employee's own vehicle cards (Profile Other tab).
        No manageVehicleCards permission required. Call for 'show my/me vehicle card(s)'
        when the user cannot list all cards. Reply ONLY from latest data.items.
        Never invent rows.
        """
        try:
            payload = client.get_own()
            slim = _slim_list_payload(payload)
            slim["freshness"] = "LIVE_FROM_HRMS — reply only from this result"
            slim["scope"] = "own"
            return _as_text(slim)
        except HrmsApiError as exc:
            return _error_text(exc)

    tools.append(list_own_vehicle_cards)

    if _can_manage():

        @tool
        def list_vehicle_card_employees() -> str:
            """List employees for Vehicle Card Employee dropdown from HRMS.
            Call when adding/editing and the user has not named an employee yet.
            SHOW the full live list. Never invent employees. User may skip = unallocated.
            """
            if access_loaded and not _can_manage():
                return _deny("view vehicle cards")
            try:
                payload = client.list_employees()
                data = _unwrap_data(payload)
                rows = data if isinstance(data, list) else []
                items = [_slim_employee(r) for r in rows if isinstance(r, dict)]
                items = [r for r in items if r]
                return _as_text(
                    {
                        "success": True,
                        "data": {"items": items, "count": len(items)},
                        "freshness": "LIVE_FROM_HRMS — reply only from this result",
                    }
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def list_vehicle_cards(
            search: str = "",
            vehicle_type: str = "",
            status: str = "",
            employee_id: str = "",
            all_records: bool = True,
            page: int = 1,
            page_size: int = 50,
        ) -> str:
            """List HR Hub Vehicle Cards.
            Show all: leave filters empty and all_records=true (matches UI).
            Pass type/status/search/employee_id only when the user named that filter.
            Call AGAIN for every list question; reply ONLY from latest data.items.
            Never invent rows. Use before edit/delete to get record id.
            """
            if access_loaded and not _can_manage():
                return _deny("view vehicle cards")
            params: dict = {}
            if all_records:
                params["all"] = "true"
            else:
                params["page"] = max(int(page or 1), 1)
                params["pageSize"] = min(max(int(page_size or 50), 1), 100)
            if search and str(search).strip():
                params["search"] = str(search).strip()[:150]
            vtype = _canon_type(vehicle_type) if str(vehicle_type or "").strip() else None
            if vtype:
                params["type"] = vtype
            st = _canon_status(status) if str(status or "").strip() else None
            if st:
                params["status"] = st
            emp = str(employee_id or "").strip()
            if emp:
                params["employeeId"] = emp
            try:
                payload = client.list_records(params)
                slim = _slim_list_payload(payload)
                slim["freshness"] = "LIVE_FROM_HRMS — reply only from this result"
                return _as_text(slim)
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.extend([list_vehicle_card_employees, list_vehicle_cards])

        @tool
        def create_vehicle_card(
            vehicle_type: str,
            card_number: str,
            price: str,
            employee_id: str = "",
            vehicle_number: str = "",
            status: str = "Active",
            notes: str = "",
        ) -> str:
            """Create a Vehicle Card (Add Card).
            Collect: type → employee (list via list_vehicle_card_employees or skip) →
            card_number → optional vehicle_number → price → status → optional notes.
            If type already named in chat, do not ask again.
            Confirm before calling. Never invent. Prefer Active HR Hub session values.
            """
            if access_loaded and not _can_manage():
                return _deny("create vehicle card")
            if session.get("hr_hub_vc_active") and session.get("hr_hub_vc_step") != "ready":
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "Vehicle Card add is not complete yet. "
                            f"Still on step={session.get('hr_hub_vc_step')}. "
                            "Do not invent fields. Ask the next field only."
                        ),
                    }
                )
            blocked = _need_confirm()
            if blocked:
                return blocked
            if session.get("hr_hub_vc_active") and session.get("hr_hub_vc_step") == "ready":
                vehicle_type = session.get("hr_hub_vc_type") or vehicle_type
                card_number = session.get("hr_hub_vc_card_number") or card_number
                if session.get("hr_hub_vc_price") is not None:
                    price = str(session.get("hr_hub_vc_price"))
                if "hr_hub_vc_vehicle_number" in session:
                    vehicle_number = str(session.get("hr_hub_vc_vehicle_number") or "")
                status = session.get("hr_hub_vc_status") or status
                if "hr_hub_vc_notes" in session:
                    notes = str(session.get("hr_hub_vc_notes") or "")
                if session.get("hr_hub_vc_employee_id"):
                    employee_id = str(session.get("hr_hub_vc_employee_id"))
                elif session.get("hr_hub_vc_employee_label"):
                    resolved, err = _resolve_employee_id(session.get("hr_hub_vc_employee_label"))
                    if err:
                        return _as_text({"success": False, "message": err})
                    employee_id = resolved or ""
            elif str(employee_id or "").strip() and not re.fullmatch(
                r"[0-9a-fA-F]{24}", str(employee_id).strip()
            ):
                resolved, err = _resolve_employee_id(employee_id)
                if err:
                    return _as_text({"success": False, "message": err})
                employee_id = resolved or ""

            payload, err = _build_payload(
                vehicle_type=vehicle_type,
                card_number=card_number,
                price=price,
                employee_id=employee_id or None,
                vehicle_number=vehicle_number,
                status=status,
                notes=notes,
            )
            if err:
                return _as_text({"success": False, "message": err})
            try:
                result = client.create_record(payload)
                data = _unwrap_data(result)
                ok = result.get("success") if isinstance(result, dict) else True
                if ok:
                    _clear_vc_add_state(session)
                return _as_text(
                    {
                        "success": ok,
                        "message": result.get("message") if isinstance(result, dict) else None,
                        "data": _slim_vehicle_card(data) if isinstance(data, dict) else data,
                        "action": "create",
                    }
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def update_vehicle_card(
            record_id: str,
            vehicle_type: str,
            card_number: str,
            price: str,
            employee_id: str = "",
            vehicle_number: str = "",
            status: str = "Active",
            notes: str = "",
        ) -> str:
            """Update/edit a Vehicle Card by Mongo id from the latest list.
            If user did not say what to change, ask first. Full body preferred;
            preserve unchanged fields from latest list. Confirm before calling.
            Never invent id.
            """
            if access_loaded and not _can_manage():
                return _deny("update vehicle card")
            blocked = _need_confirm()
            if blocked:
                return blocked
            oid = str(record_id or "").strip()
            if not oid:
                return _as_text(
                    {
                        "success": False,
                        "message": "record_id is required from the latest list_vehicle_cards.",
                    }
                )
            existing: dict = {}
            try:
                listed = client.list_records({"all": "true"})
                for row in _extract_items(listed):
                    if not isinstance(row, dict):
                        continue
                    rid = str(row.get("_id") or row.get("id") or "")
                    if rid == oid:
                        existing = row
                        break
            except HrmsApiError:
                existing = {}

            if not str(vehicle_type or "").strip() and existing.get("type"):
                vehicle_type = str(existing.get("type"))
            if not str(card_number or "").strip() and (
                existing.get("cardNumber") is not None or existing.get("card_number") is not None
            ):
                card_number = str(existing.get("cardNumber") or existing.get("card_number") or "")
            if (not str(price or "").strip()) and existing.get("price") is not None:
                price = str(existing.get("price"))
            if (not str(vehicle_number or "").strip()) and (
                existing.get("vehicleNumber") is not None
                or existing.get("vehicle_number") is not None
            ):
                vehicle_number = str(
                    existing.get("vehicleNumber") or existing.get("vehicle_number") or ""
                )
            if not str(status or "").strip() and existing.get("status"):
                status = str(existing.get("status"))
            if (not str(notes or "").strip()) and existing.get("notes") is not None:
                notes = str(existing.get("notes") or "")
            if not str(employee_id or "").strip():
                if existing.get("employeeId") is not None:
                    employee_id = str(existing.get("employeeId") or "")
                elif existing.get("employee_id") is not None:
                    employee_id = str(existing.get("employee_id") or "")
            elif not re.fullmatch(r"[0-9a-fA-F]{24}", str(employee_id).strip()):
                resolved, err = _resolve_employee_id(employee_id)
                if err:
                    return _as_text({"success": False, "message": err})
                employee_id = resolved or ""

            payload, err = _build_payload(
                vehicle_type=vehicle_type,
                card_number=card_number,
                price=price,
                employee_id=employee_id or None,
                vehicle_number=vehicle_number,
                status=status,
                notes=notes,
            )
            if err:
                return _as_text({"success": False, "message": err})
            try:
                result = client.update_record(oid, payload)
                data = _unwrap_data(result)
                return _as_text(
                    {
                        "success": result.get("success") if isinstance(result, dict) else True,
                        "message": result.get("message") if isinstance(result, dict) else None,
                        "data": _slim_vehicle_card(data) if isinstance(data, dict) else data,
                        "action": "update",
                    }
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def delete_vehicle_card(record_id: str) -> str:
            """Delete one Vehicle Card by Mongo id from the latest list (soft delete).
            Requires confirmation. Never invent id. There is no Delete All for Vehicle Cards.
            """
            if access_loaded and not _can_manage():
                return _deny("delete vehicle card")
            blocked = _need_confirm()
            if blocked:
                return blocked
            oid = str(record_id or "").strip()
            if not oid:
                return _as_text(
                    {
                        "success": False,
                        "message": "record_id is required from the latest list_vehicle_cards.",
                    }
                )
            try:
                result = client.delete_record(oid)
                return _as_text(
                    {
                        "success": result.get("success") if isinstance(result, dict) else True,
                        "message": (
                            result.get("message") if isinstance(result, dict) else "Deleted"
                        ),
                        "data": {"id": oid},
                        "action": "delete",
                    }
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.extend(
            [
                create_vehicle_card,
                update_vehicle_card,
                delete_vehicle_card,
            ]
        )

    return tools
