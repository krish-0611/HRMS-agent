import json
import re

from langchain_core.tools import tool

from core.permissions import can_access, can_any
from tools.leave_client import HrmsApiError
from tools.support_client import SupportClient

_PRIORITIES = ("low", "medium", "high")
_STATUSES = ("open", "in_progress", "resolved")
SUPPORT_FIELD_MIN = 3
_YES = re.compile(
    r"^(?:yes|yeah|yep|ok|okay|confirm|confirmed|sure|haan|ha)"
    r"(?:\s*[,!.]*)"
    r"(?:\s+(?:it\s+is\s+)?(?:confirmed|confirm|correct|right|please|go\s+ahead|do\s+it))*"
    r"\s*[.!?]*$",
    re.IGNORECASE,
)
# User must name priority; do not invent low/medium/high.
_PRIORITY_STATED = re.compile(
    r"(?i)(?:\bpriority\b\s*(?:is|:|=|-)?\s*)?\b(low|medium|med|high)\b",
)
_STOP_SUPPORT_SCAN = re.compile(
    r"(?i)\b(?:show|list|view|all)\s+(?:my\s+)?(?:support\s+)?tickets?\b|"
    r"\b(?:new|create|apply|raise|open)\s+(?:a\s+|new\s+)?(?:support\s+)?tickets?\b",
)


def _as_text(payload) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str)


def _message_text(message) -> str:
    content = getattr(message, "content", "")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("text"):
                parts.append(str(block["text"]))
        return "\n".join(part for part in parts if part).strip()
    return ""


def _normalize_priority_token(raw: str) -> str:
    token = str(raw or "").strip().lower()
    if token == "med":
        return "medium"
    if token in _PRIORITIES:
        return token
    return ""


def _priority_from_text(text: str) -> str:
    """Return low|medium|high only when the user named a priority in this text."""
    matches = list(_PRIORITY_STATED.finditer(text or ""))
    if not matches:
        return ""
    return _normalize_priority_token(matches[-1].group(1))


def _recent_user_stated_priority(session: dict) -> str:
    """Scan THIS support-create turn for a user-named priority.

    Never invent a default. Never reuse an older ticket's priority after a new
    create/apply ticket line that did not name priority again.
    """
    for message in reversed(session.get("messages") or []):
        if message.__class__.__name__ != "HumanMessage":
            continue
        text = _message_text(message)
        if not text or _YES.fullmatch(text):
            continue
        stated = _priority_from_text(text)
        if stated:
            return stated
        # New create / list boundary with no priority in this line → stop
        # (do not carry priority from a previous ticket).
        if _STOP_SUPPORT_SCAN.search(text):
            break
    return ""


def support_priority_prompt_note(session: dict) -> str:
    """Dynamic prompt note: reuse same-turn priority; never invent; no cross-ticket reuse."""
    stated = _recent_user_stated_priority(session)
    if stated:
        return (
            f"Priority already named for THIS support create turn: {stated}. "
            "Do not ask for priority again. Use this exact priority in confirmation "
            "and create_support_ticket. Never invent a different priority. "
            "If the user later starts another new ticket without naming priority, "
            "ask low/medium/high again — do not reuse an older ticket's priority."
        )
    return (
        "No priority named yet for THIS support create turn. "
        "Ask the user to choose low, medium, or high before confirm/create. "
        "Never invent or default to low. "
        "Do not reuse priority from a previous ticket in this chat."
    )


def _missing_priority_payload() -> str:
    return _as_text(
        {
            "success": False,
            "message": (
                "Priority is missing for this support ticket. "
                "Ask the user to choose low, medium, or high. "
                "Do not invent or default to low. "
                "Do not reuse priority from a previous ticket. "
                "Do not ask for confirmation again until priority is set. "
                "Do not create the ticket."
            ),
        }
    )


def _empty_support_behalf() -> dict:
    return {
        "active": False,
        "user_id": "",
        "name": "",
        "allowed_ids": [],
    }


def clear_support_behalf(session: dict) -> None:
    session["support_behalf"] = _empty_support_behalf()


def _support_behalf(session: dict) -> dict:
    current = session.get("support_behalf")
    if not isinstance(current, dict):
        current = _empty_support_behalf()
        session["support_behalf"] = current
    current.setdefault("active", False)
    current.setdefault("user_id", "")
    current.setdefault("name", "")
    current.setdefault("allowed_ids", [])
    return current


def _remember_support_search(session: dict, items: list) -> None:
    """Lock on-behalf candidates from the latest employee search (dynamic ids only)."""
    behalf = _support_behalf(session)
    allowed: list[str] = []
    names: dict[str, str] = {}
    for row in items:
        if not isinstance(row, dict):
            continue
        uid = str(row.get("user_id") or "").strip()
        if not uid:
            continue
        allowed.append(uid)
        names[uid] = str(row.get("name") or "").strip()
    behalf["active"] = True
    behalf["allowed_ids"] = allowed
    if len(allowed) == 1:
        behalf["user_id"] = allowed[0]
        behalf["name"] = names.get(allowed[0], "")
    else:
        # Multiple / empty list: wait for an explicit pick; do not invent.
        behalf["user_id"] = ""
        behalf["name"] = ""


# On-behalf only for clear "another person" wording — NOT "ticket for Attendance"
# (category name). Broad "ticket for X" falsely denied employee own-create.
_FOR_OTHER_SUPPORT = re.compile(
    r"(?i)\b(?:"
    r"for\s+another(?:\s+employee|\s+person|\s+user)?|"
    r"on\s+behalf|"
    r"for\s+someone\s+else|"
    r"(?:create|apply|raise|open)\s+(?:a\s+|new\s+)?(?:support\s+)?ticket\s+for\s+"
    r"(?:"
    r"another(?:\s+employee|\s+person|\s+user)?|"
    r"someone\s+else|"
    r"(?:an?\s+)?(?:employee|colleague|teammate|person|user)\b"
    r")"
    r")",
)

# Own create: "ticket for <Category>, subcategory/subject/..." is NOT on-behalf.
_OWN_TICKET_FOR_CATEGORY = re.compile(
    r"(?i)(?:support\s+)?ticket\s+for\s+.{0,80}?"
    r"(?:,\s*|\s+)(?:subcategory|subject|description|priority)\b"
)


def _recent_for_other_support_intent(session: dict) -> bool:
    """True when this create turn is clearly on-behalf (not category title / own fields)."""
    for message in reversed(session.get("messages") or []):
        if message.__class__.__name__ != "HumanMessage":
            continue
        text = _message_text(message)
        if not text or _YES.fullmatch(text):
            continue
        if _OWN_TICKET_FOR_CATEGORY.search(text):
            # e.g. "ticket for Attendance, subcategory clock in..." → own create
            if _STOP_SUPPORT_SCAN.search(text):
                break
            continue
        if _FOR_OTHER_SUPPORT.search(text):
            return True
        if _STOP_SUPPORT_SCAN.search(text):
            break
    return False


def _validate_support_text_fields(subject: str, description: str) -> str | None:
    """Return error payload when subject/description fail min length — ask immediately."""
    sub = " ".join(str(subject or "").split())
    desc = " ".join(str(description or "").split())
    if len(sub) < SUPPORT_FIELD_MIN:
        return _as_text(
            {
                "success": False,
                "message": (
                    f"Subject is too short ({len(sub)} characters). "
                    f"It must be at least {SUPPORT_FIELD_MIN} characters. "
                    "Ask only for a longer subject now. Do not create the ticket."
                ),
            }
        )
    if len(desc) < SUPPORT_FIELD_MIN:
        return _as_text(
            {
                "success": False,
                "message": (
                    f"Description is too short ({len(desc)} characters). "
                    f"It must be at least {SUPPORT_FIELD_MIN} characters. "
                    "Ask only for a longer description now. Do not create the ticket."
                ),
            }
        )
    return None


def _error_text(exc: HrmsApiError) -> str:
    return _as_text(
        {
            "success": False,
            "message": exc.message,
            "status_code": exc.status_code,
        }
    )


def _slim_ref(value):
    if not isinstance(value, dict):
        return value
    row = {}
    if "_id" in value:
        row["_id"] = value["_id"]
    for key in ("title", "name", "firstName", "lastName", "ticket_id", "email", "user_code"):
        if key in value:
            row[key] = value[key]
    return row


def _user_id_from_employee(item: dict) -> str:
    """BE create created_by must be User Mongo _id (employee.userId._id)."""
    user = item.get("userId")
    if isinstance(user, dict) and user.get("_id"):
        return str(user["_id"])
    if user is not None and not isinstance(user, dict):
        return str(user)
    return ""


def _slim_employee_for_support(item):
    """Slim employee row for create-for-other (name → user_id)."""
    if not isinstance(item, dict):
        return item
    user_id = _user_id_from_employee(item)
    first = str(item.get("firstName") or "").strip()
    last = str(item.get("lastName") or "").strip()
    name = f"{first} {last}".strip()
    row = {}
    if user_id:
        row["user_id"] = user_id
    if name:
        row["name"] = name
    if first:
        row["firstName"] = first
    if last:
        row["lastName"] = last
    user = item.get("userId")
    if isinstance(user, dict):
        if user.get("email"):
            row["email"] = user["email"]
        if user.get("user_code"):
            row["user_code"] = user["user_code"]
    elif item.get("email"):
        row["email"] = item["email"]
    return row


def _slim_employees_payload(payload):
    """Normalize GET /api/employees list/paginated shapes for the model."""
    if not isinstance(payload, dict):
        return payload
    data = payload.get("data")
    items = []
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        if isinstance(data.get("employees"), list):
            items = data["employees"]
        elif isinstance(data.get("items"), list):
            items = data["items"]
    slim = [
        _slim_employee_for_support(x)
        for x in items
        if isinstance(x, dict) and _user_id_from_employee(x)
    ]
    return {
        "success": payload.get("success"),
        "message": payload.get("message"),
        "data": {"items": slim, "count": len(slim)},
    }


def _slim_category(item):
    if not isinstance(item, dict):
        return item
    row = {}
    if "_id" in item:
        row["_id"] = item["_id"]
    if "title" in item:
        row["title"] = item["title"]
    if "description" in item:
        row["description"] = item["description"]
    if "category_id" in item:
        row["category_id"] = _slim_ref(item["category_id"])
    subs = item.get("subcategories")
    if isinstance(subs, list):
        row["subcategories"] = [_slim_ref(s) for s in subs if isinstance(s, dict)]
    return row


def _slim_ticket(item):
    if not isinstance(item, dict):
        return item
    row = {}
    for key in (
        "_id",
        "ticket_id",
        "subject",
        "description",
        "status",
        "priority",
        "createdAt",
        "updatedAt",
        "resolved_at",
        "closed_at",
    ):
        if key in item:
            row[key] = item[key]
    if "category_id" in item:
        row["category_id"] = _slim_ref(item["category_id"])
    if "subcategory_id" in item:
        row["subcategory_id"] = _slim_ref(item["subcategory_id"])
    if "created_by" in item:
        row["created_by"] = _slim_ref(item["created_by"])
    notes = item.get("admin_notes")
    if isinstance(notes, list) and notes:
        slim_notes = []
        for note in notes[-5:]:
            if not isinstance(note, dict):
                continue
            slim_notes.append(
                {
                    k: note[k]
                    for k in ("note", "created_at")
                    if k in note
                }
            )
        row["admin_notes"] = slim_notes
    return row


def _slim_envelope(payload, data):
    if not isinstance(payload, dict):
        return payload
    return {
        "success": payload.get("success"),
        "message": payload.get("message"),
        "data": data,
    }


def _slim_categories_payload(payload):
    if not isinstance(payload, dict):
        return payload
    data = payload.get("data")
    # BE returns { items: [...] } for active/admin category list.
    if isinstance(data, dict) and isinstance(data.get("items"), list):
        return _slim_envelope(
            payload,
            {"items": [_slim_category(x) for x in data["items"]]},
        )
    if isinstance(data, list):
        return _slim_envelope(payload, [_slim_category(x) for x in data])
    if isinstance(data, dict):
        return _slim_envelope(payload, _slim_category(data))
    return {
        "success": payload.get("success"),
        "message": payload.get("message"),
        "data": data,
    }


def _category_items(payload):
    """Extract category dicts from a list_active_categories-style payload."""
    if not isinstance(payload, dict):
        return []
    data = payload.get("data")
    if isinstance(data, dict) and isinstance(data.get("items"), list):
        return [x for x in data["items"] if isinstance(x, dict)]
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    return []


def _norm_label(value) -> str:
    return " ".join(str(value or "").strip().lower().split())


def _find_category_row(categories, category_id, category_title):
    """Match live category by title and/or _id. Title wins on conflict (confirmation names)."""
    cat_id = str(category_id or "").strip()
    cat_title = str(category_title or "").strip()
    by_title = None
    by_id = None
    if cat_title:
        want = _norm_label(cat_title)
        for row in categories:
            if _norm_label(row.get("title")) == want:
                by_title = row
                break
    if cat_id:
        for row in categories:
            if str(row.get("_id") or "") == cat_id:
                by_id = row
                break
    if by_title is not None and by_id is not None:
        if str(by_title.get("_id") or "") == str(by_id.get("_id") or ""):
            return by_title, None
        # Wrong sibling id + correct spoken title → keep title (e.g. Tech vs payroll).
        return by_title, None
    if by_title is not None:
        return by_title, None
    if by_id is not None:
        return by_id, None
    if not cat_id and not cat_title:
        return None, (
            "category_id or category_title is required from list_support_categories. "
            "Do not invent."
        )
    return None, (
        "Category not found in live list_support_categories. "
        "Re-call that tool and use the exact _id and title. Do not invent."
    )


def _find_subcategory_row(live_subs, subcategory_id, subcategory_title):
    """Match subcategory under the selected category by _id and/or title."""
    sub_id = str(subcategory_id or "").strip()
    sub_title = str(subcategory_title or "").strip()
    by_title = None
    by_id = None
    if sub_title:
        want = _norm_label(sub_title)
        for row in live_subs:
            if _norm_label(row.get("title")) == want:
                by_title = row
                break
    if sub_id:
        for row in live_subs:
            if str(row.get("_id") or "") == sub_id:
                by_id = row
                break
    if by_title is not None and by_id is not None:
        if str(by_title.get("_id") or "") == str(by_id.get("_id") or ""):
            return by_title, None
        # Do not silently pick Today vs Yesterday — force a consistent pair.
        return None, (
            "subcategory_id and subcategory_title point to different subcategories. "
            "Re-call list_support_categories and pass the matching _id and title from the "
            "same confirmed subcategory row. Do not switch to another subcategory."
        )
    if by_id is not None:
        return by_id, None
    if by_title is not None:
        return by_title, None
    if not sub_id and not sub_title:
        return None, (
            "Subcategory is required for this category. "
            "Pass subcategory_id and/or subcategory_title from list_support_categories. "
            "Do not invent."
        )
    return None, (
        "Subcategory not found under the selected category in live list_support_categories. "
        "Re-call that tool and use the exact _id and title from the confirmed row. "
        "Do not invent or pick a different subcategory."
    )


def _resolve_create_category_ids(categories, category_id, subcategory_id, category_title, subcategory_title):
    """Map create args to live Mongo ids from the latest categories API (id and/or title)."""
    matched, err = _find_category_row(categories, category_id, category_title)
    if err:
        return None, err

    resolved_cat = str(matched.get("_id") or "")
    if not resolved_cat:
        return None, "Selected category has no _id. Call list_support_categories again."

    subs = matched.get("subcategories")
    if not isinstance(subs, list):
        subs = []
    live_subs = [s for s in subs if isinstance(s, dict)]
    sub_id = str(subcategory_id or "").strip()
    sub_title = str(subcategory_title or "").strip()

    if not live_subs:
        if sub_id or sub_title:
            return None, (
                "This category has no subcategories. "
                "Omit subcategory_id and subcategory_title."
            )
        return {
            "category_id": resolved_cat,
            "subcategory_id": None,
        }, None

    matched_sub, sub_err = _find_subcategory_row(live_subs, subcategory_id, subcategory_title)
    if sub_err:
        return None, sub_err

    resolved_sub = str(matched_sub.get("_id") or "")
    if not resolved_sub:
        return None, "Selected subcategory has no _id. Call list_support_categories again."

    return {
        "category_id": resolved_cat,
        "subcategory_id": resolved_sub,
    }, None


def _slim_stats_payload(payload):
    if not isinstance(payload, dict):
        return payload
    data = payload.get("data")
    if isinstance(data, dict):
        row = {}
        for key in ("total", "open", "in_progress", "resolved", "highPriority", "high_priority"):
            if key in data:
                row[key] = data[key]
        return _slim_envelope(payload, row)
    return {
        "success": payload.get("success"),
        "message": payload.get("message"),
        "data": data,
    }


def _slim_ticket_list_payload(payload):
    if not isinstance(payload, dict):
        return payload
    data = payload.get("data")
    if isinstance(data, dict):
        slim = {}
        items = data.get("items")
        if isinstance(items, list):
            slim["items"] = [_slim_ticket(x) for x in items]
        if "pagination" in data:
            slim["pagination"] = data.get("pagination")
        return _slim_envelope(payload, slim)
    if isinstance(data, list):
        return _slim_envelope(payload, [_slim_ticket(x) for x in data])
    return {
        "success": payload.get("success"),
        "message": payload.get("message"),
        "data": data,
    }


def _slim_ticket_payload(payload):
    if not isinstance(payload, dict):
        return payload
    data = payload.get("data")
    if isinstance(data, dict):
        return _slim_envelope(payload, _slim_ticket(data))
    return {
        "success": payload.get("success"),
        "message": payload.get("message"),
        "data": data,
    }


def _clean_list_params(
    status: str = "",
    priority: str = "",
    category_id: str = "",
    subcategory_id: str = "",
    keyword: str = "",
    page: int = 1,
    limit: int = 20,
) -> dict:
    params: dict = {
        "page": page or 1,
        "limit": min(max(int(limit or 20), 1), 100),
    }
    if status and str(status).strip():
        params["status"] = str(status).strip()
    if priority and str(priority).strip().lower() in _PRIORITIES:
        params["priority"] = str(priority).strip().lower()
    if category_id and str(category_id).strip():
        params["category_id"] = str(category_id).strip()
    if subcategory_id and str(subcategory_id).strip():
        params["subcategory_id"] = str(subcategory_id).strip()
    if keyword and str(keyword).strip():
        params["keyword"] = str(keyword).strip()
    return params


_MONGO_OID = re.compile(r"^[a-fA-F0-9]{24}$")


def _parse_id_list(raw: str) -> list[str]:
    text = str(raw or "").strip()
    if not text:
        return []
    if text.startswith("["):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except Exception:
            pass
    parts = re.split(r"[\s,;]+", text)
    return [p.strip().strip("\"'") for p in parts if p.strip().strip("\"'")]


def _ticket_rows_from_list_payload(payload) -> list[dict]:
    if not isinstance(payload, dict):
        return []
    data = payload.get("data")
    if isinstance(data, dict):
        items = data.get("items")
        return [x for x in items if isinstance(x, dict)] if isinstance(items, list) else []
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    return []


def _resolve_ticket_mongo_id(client: SupportClient, raw_id: str, *, can_admin: bool, can_own: bool):
    """Return (mongo_id, error_message). Display ticket_id codes resolve via list keyword."""
    value = str(raw_id or "").strip()
    if not value:
        return None, (
            "ticket_id is required. Use the Mongo _id from the latest support list/detail tool. "
            "Display ticket codes are not Mongo ids — resolve them first."
        )
    if _MONGO_OID.fullmatch(value):
        return value, None

    # Display code (e.g. 261120263O) or other non-ObjectId → resolve via keyword search.
    matches: list[dict] = []
    seen: set[str] = set()
    params = _clean_list_params(keyword=value, page=1, limit=50)

    def _collect(payload) -> None:
        for row in _ticket_rows_from_list_payload(payload):
            mid = str(row.get("_id") or "").strip()
            if not mid or mid in seen:
                continue
            display = str(row.get("ticket_id") or "").strip()
            if display.lower() == value.lower() or mid == value:
                seen.add(mid)
                matches.append(row)

    try:
        if can_admin:
            _collect(client.list_admin_tickets(params))
        if can_own and not matches:
            _collect(client.list_my_tickets(params))
    except HrmsApiError as exc:
        return None, (
            f"Could not resolve display ticket id '{value}' to Mongo _id: "
            f"{getattr(exc, 'message', None) or str(exc)}"
        )

    if len(matches) == 1:
        mid = str(matches[0].get("_id") or "").strip()
        if mid:
            return mid, None
        return None, (
            f"Matched ticket '{value}' has no Mongo _id. "
            "Re-call list_admin_support_tickets / list_my_support_tickets."
        )
    if len(matches) > 1:
        codes = [
            str(r.get("ticket_id") or r.get("_id") or "").strip()
            for r in matches[:8]
        ]
        return None, (
            f"Multiple tickets matched '{value}' ({', '.join(c for c in codes if c)}). "
            "Ask the user which one, then use that row's Mongo _id. Do not invent."
        )
    return None, (
        f"No support ticket matched '{value}'. "
        "Call list_admin_support_tickets or list_my_support_tickets, then use the row's "
        "Mongo _id (not the display ticket_id). Do not invent a permission denial."
    )


def build_support_tools(token: str, session: dict) -> list:
    """Support tools gated by session access when access_loaded is true."""
    client = SupportClient(token)
    access = session.get("access") or {}
    access_loaded = bool(session.get("access_loaded"))

    def _allowed(module: str, permission: str) -> bool:
        if not access_loaded:
            return True
        return can_access(access, module, permission)

    def _can_view_own() -> bool:
        if not access_loaded:
            return True
        return can_access(access, "employeeSupport", "viewTickets")

    def _can_create() -> bool:
        if not access_loaded:
            return True
        return can_any(
            access,
            [
                ("employeeSupport", "createTicket"),
                ("adminSupport", "viewAdminTickets"),
            ],
        )

    def _can_admin_list() -> bool:
        if not access_loaded:
            return True
        return can_access(access, "adminSupport", "viewAdminTickets")

    def _can_manage_categories() -> bool:
        if not access_loaded:
            return True
        return can_access(access, "adminSupport", "manageCategories")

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

    if _can_view_own() or _can_create() or _can_admin_list() or _can_manage_categories():

        @tool
        def list_support_categories() -> str:
            """List active support ticket categories and their subcategories from HRMS.
            Call before create_support_ticket so category_id / subcategory_id are real ids.
            Reply only from this tool. Do not invent category or subcategory names or ids.
            """
            try:
                payload = _slim_categories_payload(client.list_active_categories())
                if isinstance(payload, dict):
                    stated = _recent_user_stated_priority(session)
                    if stated:
                        payload["priority_already_set"] = stated
                        payload["next_step"] = (
                            f"Priority for THIS create is already {stated} "
                            "(user named it this turn). Do not ask priority again. "
                            "Ask only the next missing field "
                            "(category/subcategory/subject/description). "
                            "Never invent priority."
                        )
                    else:
                        payload["next_step"] = (
                            "Ask category (and subcategory if needed), then subject, "
                            "description, then priority (low/medium/high). "
                            "If the user already named priority this turn, skip asking. "
                            "Never invent or default priority. Never reuse an older "
                            "ticket's priority."
                        )
                return _as_text(payload)
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.append(list_support_categories)

    if _can_view_own():

        @tool
        def list_my_support_tickets(
            status: str = "",
            priority: str = "",
            category_id: str = "",
            keyword: str = "",
            page: int = 1,
            limit: int = 20,
        ) -> str:
            """List the logged-in user's support tickets.
            Optional filters: status (open,in_progress,resolved or comma-list),
            priority (low|medium|high), category_id, keyword (subject/ticket id).
            Reply only from this tool. Do not invent tickets.
            """
            if access_loaded and not _allowed("employeeSupport", "viewTickets"):
                return _deny("view support tickets")
            params = _clean_list_params(
                status=status,
                priority=priority,
                category_id=category_id,
                keyword=keyword,
                page=page,
                limit=limit,
            )
            try:
                return _as_text(_slim_ticket_list_payload(client.list_my_tickets(params)))
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.append(list_my_support_tickets)

    if _can_view_own() or _can_admin_list():

        @tool
        def get_support_ticket(ticket_id: str) -> str:
            """Get one support ticket by Mongo _id from the latest list tool.
            ticket_id must be _id (not row number). Reply only from this tool.
            """
            if access_loaded and not can_any(
                access,
                [
                    ("employeeSupport", "viewTickets"),
                    ("adminSupport", "viewAdminTickets"),
                ],
            ):
                return _deny("view support ticket")
            try:
                return _as_text(
                    _slim_ticket_payload(client.get_ticket(str(ticket_id).strip()))
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.append(get_support_ticket)

    if _can_create():

        @tool
        def create_support_ticket(
            subject: str,
            description: str,
            category_id: str,
            priority: str,
            subcategory_id: str = "",
            category_title: str = "",
            subcategory_title: str = "",
            created_by: str = "",
        ) -> str:
            """Create a support ticket.
            Default (omit created_by): ticket is for the logged-in user.
            On-behalf (admin): created_by MUST be user_id from the latest
            search_employees_for_support row. Never invent created_by. Never use
            employee document _id. If on-behalf is active and created_by is missing,
            this tool fails — do not create under the admin by accident.
            category_id / subcategory_id and titles must come from list_support_categories.
            If the category has subcategories, subcategory is required. Otherwise omit it.
            Field order: category → subcategory → subject → description → priority.
            priority must be user-named this turn (never invent/default to low).
            subject/description min 3 chars (validated here). Requires confirmation (yes).
            """
            if access_loaded and not _can_create():
                return _deny("create support ticket")
            blocked = _need_confirm()
            if blocked:
                return blocked
            field_err = _validate_support_text_fields(subject, description)
            if field_err:
                return field_err
            stated_priority = _recent_user_stated_priority(session)
            if not stated_priority:
                return _missing_priority_payload()
            pri = str(priority or "").strip().lower()
            if pri == "med":
                pri = "medium"
            # Prefer the priority the user named over any invented tool arg.
            if stated_priority:
                pri = stated_priority
            if pri not in _PRIORITIES:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "priority must be low, medium, or high. "
                            "Do not create the ticket."
                        ),
                    }
                )
            behalf = _support_behalf(session)
            created_by_id = str(created_by or "").strip() or str(
                behalf.get("user_id") or ""
            ).strip()
            for_other = _recent_for_other_support_intent(session)
            # On-behalf only when clearly for another person or an id is resolved.
            # Bare "for other" (category Other) is NOT on-behalf.
            on_behalf = bool(for_other or created_by_id)
            if on_behalf:
                if access_loaded and not _can_admin_list():
                    return _deny("create a support ticket for another employee")
                if not created_by_id:
                    return _as_text(
                        {
                            "success": False,
                            "message": (
                                "On-behalf create requires created_by = user_id from "
                                "search_employees_for_support. Call empty search first "
                                "if no employee is named, show the list, then search/pick "
                                "one employee. Do not invent an id. Do not create the "
                                "ticket under the logged-in admin."
                            ),
                        }
                    )
                allowed = [
                    str(x).strip()
                    for x in (behalf.get("allowed_ids") or [])
                    if str(x).strip()
                ]
                if allowed and created_by_id not in allowed:
                    return _as_text(
                        {
                            "success": False,
                            "message": (
                                "created_by must be a user_id from the latest "
                                "search_employees_for_support result. Do not invent. "
                                "Do not create."
                            ),
                        }
                    )
            else:
                # Own ticket — drop any stale search lock from an earlier turn.
                clear_support_behalf(session)
            try:
                cat_payload = client.list_active_categories()
            except HrmsApiError as exc:
                return _error_text(exc)
            resolved, err = _resolve_create_category_ids(
                _category_items(cat_payload),
                category_id=category_id,
                subcategory_id=subcategory_id,
                category_title=category_title,
                subcategory_title=subcategory_title,
            )
            if err:
                return _as_text({"success": False, "message": err})
            payload = {
                "subject": " ".join(str(subject or "").split()),
                "description": " ".join(str(description or "").split()),
                "category_id": resolved["category_id"],
                "priority": pri,
            }
            if resolved.get("subcategory_id"):
                payload["subcategory_id"] = resolved["subcategory_id"]
            if on_behalf and created_by_id:
                payload["created_by"] = created_by_id
            try:
                result = _slim_ticket_payload(client.create_ticket(payload))
            except HrmsApiError as exc:
                return _error_text(exc)
            clear_support_behalf(session)
            return _as_text(result)

        tools.append(create_support_ticket)

    if _can_admin_list():

        @tool
        def search_employees_for_support(search: str = "", limit: int = 0) -> str:
            """List/search employees to create a support ticket on their behalf (admin).
            CRITICAL: when creating for another employee and no person is named yet,
            call with empty search FIRST and show the live list (name + code) — do not
            ask for name/code before listing. If they typed a name/code, pass that as search.
            Returns user_id (User Mongo _id) — pass that as created_by on create_support_ticket.
            If multiple matches, list them and ask which one. Never invent a user_id.
            Never pick the first row yourself. Reply only from this tool.
            """
            if access_loaded and not _allowed("adminSupport", "viewAdminTickets"):
                return _deny("search employees for support ticket create")
            q = str(search or "").strip()
            params: dict = {"status": "active"}
            if q:
                params["search"] = q
            default_lim = 100 if not q else 20
            lim = int(limit or 0) or default_lim
            params["limit"] = min(max(lim, 1), 100)
            params["page"] = 1
            try:
                payload = _slim_employees_payload(client.list_employees(params))
            except HrmsApiError as exc:
                return _error_text(exc)
            items = []
            if isinstance(payload, dict):
                data = payload.get("data")
                if isinstance(data, dict) and isinstance(data.get("items"), list):
                    items = data["items"]
                _remember_support_search(session, items)
                if not q:
                    payload["next_step"] = (
                        "Show this employee list to the user and ask which employee "
                        "to create the support ticket for. Do not pick the first row. "
                        "Do not ask category/subject/description/priority until they "
                        "name one employee from this list. Then continue the normal "
                        "create order. On create_support_ticket pass created_by = "
                        "that row's user_id."
                    )
                elif len(items) == 1:
                    row = items[0] if isinstance(items[0], dict) else {}
                    payload["next_step"] = (
                        f"Employee resolved: {row.get('name') or 'selected'}. "
                        "Use this row's user_id as created_by on create_support_ticket. "
                        "Ask only the next missing field in order: category → "
                        "subcategory (if any) → subject → description → priority. "
                        "Do not dump every field at once."
                    )
                elif len(items) > 1:
                    payload["next_step"] = (
                        "Multiple employees matched. List them and ask which one. "
                        "Do not pick the first row. Do not invent a user_id."
                    )
            return _as_text(payload)

        tools.append(search_employees_for_support)

        @tool
        def list_admin_support_tickets(
            status: str = "",
            priority: str = "",
            category_id: str = "",
            keyword: str = "",
            page: int = 1,
            limit: int = 20,
        ) -> str:
            """List org/admin support tickets (adminSupport.viewAdminTickets).
            Optional filters: status, priority, category_id, keyword.
            Reply only from this tool. Do not invent tickets or counts.
            """
            if access_loaded and not _allowed("adminSupport", "viewAdminTickets"):
                return _deny("list admin support tickets")
            params = _clean_list_params(
                status=status,
                priority=priority,
                category_id=category_id,
                keyword=keyword,
                page=page,
                limit=limit,
            )
            try:
                return _as_text(
                    _slim_ticket_list_payload(client.list_admin_tickets(params))
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.append(list_admin_support_tickets)

    if (not access_loaded) or _allowed("adminSupport", "updateTicketStatus"):

        @tool
        def update_support_ticket_status(ticket_id: str, status: str) -> str:
            """Update support ticket status (admin).
            ticket_id = _id from latest list_admin_support_tickets / get_support_ticket.
            status must be open, in_progress, or resolved.
            Requires confirmation (yes) before calling.
            """
            if access_loaded and not _allowed("adminSupport", "updateTicketStatus"):
                return _deny("update support ticket status")
            blocked = _need_confirm()
            if blocked:
                return blocked
            st = str(status or "").strip().lower()
            if st not in _STATUSES:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "status must be open, in_progress, or resolved. "
                            "Do not update."
                        ),
                    }
                )
            try:
                return _as_text(
                    _slim_ticket_payload(
                        client.update_status(str(ticket_id).strip(), st)
                    )
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.append(update_support_ticket_status)

    if (not access_loaded) or _allowed("adminSupport", "updateTicketMeta"):

        @tool
        def update_support_ticket_meta(
            ticket_id: str,
            status: str = "",
            priority: str = "",
            category_id: str = "",
            subcategory_id: str = "",
            category_title: str = "",
            subcategory_title: str = "",
            note: str = "",
        ) -> str:
            """Update support ticket meta (admin): status/priority/category/subcategory/note.
            Send only fields that should change. ticket_id from latest admin/my list.
            For category change: pass category_id and/or category_title from
            list_support_categories / list_admin_support_categories (same row).
            If that live category has subcategories, also pass subcategory_id and/or
            subcategory_title from that same list. If it has none, omit subcategory —
            the tool clears the old subcategory. Do not invent that a no-sub category
            requires a subcategory. Requires confirmation (yes) before calling.
            """
            if access_loaded and not _allowed("adminSupport", "updateTicketMeta"):
                return _deny("update support ticket meta")
            blocked = _need_confirm()
            if blocked:
                return blocked
            payload: dict = {}
            if status and str(status).strip():
                st = str(status).strip().lower()
                if st not in _STATUSES:
                    return _as_text(
                        {
                            "success": False,
                            "message": "status must be open, in_progress, or resolved.",
                        }
                    )
                payload["status"] = st
            if priority and str(priority).strip():
                pri = str(priority).strip().lower()
                if pri not in _PRIORITIES:
                    return _as_text(
                        {
                            "success": False,
                            "message": "priority must be low, medium, or high.",
                        }
                    )
                payload["priority"] = pri
            cat_id = str(category_id or "").strip()
            cat_title = str(category_title or "").strip()
            sub_id = str(subcategory_id or "").strip()
            sub_title = str(subcategory_title or "").strip()
            # Category change: resolve against live API (same rules as create).
            # No-sub category → clear subcategory_id so old sub does not block update.
            if cat_id or cat_title:
                try:
                    cat_payload = client.list_active_categories()
                except HrmsApiError as exc:
                    return _error_text(exc)
                resolved, err = _resolve_create_category_ids(
                    _category_items(cat_payload),
                    category_id=cat_id,
                    subcategory_id=sub_id,
                    category_title=cat_title,
                    subcategory_title=sub_title,
                )
                if err:
                    return _as_text({"success": False, "message": err})
                payload["category_id"] = resolved["category_id"]
                if resolved.get("subcategory_id"):
                    payload["subcategory_id"] = resolved["subcategory_id"]
                else:
                    payload["subcategory_id"] = None
            elif sub_id:
                payload["subcategory_id"] = sub_id
            if note and str(note).strip():
                payload["note"] = str(note).strip()
            if not payload:
                return _as_text(
                    {
                        "success": False,
                        "message": "No meta fields were provided. Do not update.",
                    }
                )
            try:
                return _as_text(
                    _slim_ticket_payload(
                        client.update_meta(str(ticket_id).strip(), payload)
                    )
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def add_support_ticket_note(ticket_id: str, note: str) -> str:
            """Add an admin note on a support ticket.
            ticket_id from latest admin list. Requires confirmation (yes).
            """
            if access_loaded and not _allowed("adminSupport", "updateTicketMeta"):
                return _deny("add support ticket note")
            blocked = _need_confirm()
            if blocked:
                return blocked
            text = str(note or "").strip()
            if not text:
                return _as_text(
                    {
                        "success": False,
                        "message": "note is required. Do not add an empty note.",
                    }
                )
            try:
                return _as_text(
                    _slim_ticket_payload(
                        client.add_note(str(ticket_id).strip(), text)
                    )
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.extend([update_support_ticket_meta, add_support_ticket_note])

    if (not access_loaded) or _allowed("adminSupport", "deleteTicket"):

        @tool
        def delete_support_ticket(ticket_id: str) -> str:
            """Cancel/delete a support ticket (admin). HRMS UI Cancel = this same DELETE.
            Prefer Mongo _id from latest list_admin_support_tickets / list_my_support_tickets /
            get_support_ticket. If a display ticket_id code is passed, this tool resolves it
            to Mongo _id via list keyword search — never invent denial or invent an id.
            Requires confirmation (yes). Do not use leave/holiday delete tools.
            """
            if access_loaded and not _allowed("adminSupport", "deleteTicket"):
                return _deny("delete support ticket")
            blocked = _need_confirm()
            if blocked:
                return blocked
            mongo_id, resolve_err = _resolve_ticket_mongo_id(
                client,
                ticket_id,
                can_admin=_can_admin_list(),
                can_own=_can_view_own(),
            )
            if resolve_err:
                return _as_text({"success": False, "message": resolve_err})
            try:
                return _as_text(client.delete_ticket(str(mongo_id)))
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.append(delete_support_ticket)

    if (not access_loaded) or _allowed("adminSupport", "deleteAllRecords"):

        @tool
        def bulk_delete_support_tickets(ticket_ids: str) -> str:
            """Bulk-delete support tickets (HRMS Support Delete All).
            ticket_ids: comma-separated Mongo _id values (or JSON array) from the latest
            list_admin_support_tickets for the filter the user asked (e.g. all open,
            all resolved). Never invent ids. Never use row numbers or display ticket codes.
            Requires adminSupport.deleteAllRecords. Confirm filter/count first (yes).
            Single ticket → prefer delete_support_ticket (Cancel/delete).
            """
            if access_loaded and not _allowed("adminSupport", "deleteAllRecords"):
                return _deny("bulk-delete support tickets")
            blocked = _need_confirm()
            if blocked:
                return blocked
            ids = _parse_id_list(ticket_ids)
            if not ids:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "ticket_ids is required (comma-separated Mongo _ids "
                            "from the latest list_admin_support_tickets)."
                        ),
                    }
                )
            # Resolve any display codes mixed into the list (same as single delete).
            resolved: list[str] = []
            for raw in ids:
                if _MONGO_OID.fullmatch(raw):
                    resolved.append(raw)
                    continue
                mid, err = _resolve_ticket_mongo_id(
                    client,
                    raw,
                    can_admin=_can_admin_list(),
                    can_own=_can_view_own(),
                )
                if err:
                    return _as_text({"success": False, "message": err})
                resolved.append(str(mid))
            # De-dupe while preserving order
            unique: list[str] = []
            seen_ids: set[str] = set()
            for mid in resolved:
                if mid in seen_ids:
                    continue
                seen_ids.add(mid)
                unique.append(mid)
            if len(unique) > 500:
                return _as_text(
                    {
                        "success": False,
                        "message": "Too many ids in one request (max 500). Split the batch.",
                    }
                )
            try:
                return _as_text(client.bulk_delete_tickets(unique))
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.append(bulk_delete_support_tickets)

    if _can_admin_list():

        @tool
        def get_support_ticket_stats() -> str:
            """Get admin support ticket counts (total/open/in_progress/resolved).
            Use for: how many open tickets, support stats, ticket summary counts.
            Reply only from this tool. Do not invent counts.
            """
            if access_loaded and not _allowed("adminSupport", "viewAdminTickets"):
                return _deny("view support ticket stats")
            try:
                return _as_text(_slim_stats_payload(client.get_admin_stats()))
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.append(get_support_ticket_stats)

    if _can_manage_categories():

        @tool
        def list_admin_support_categories() -> str:
            """List admin support categories/subcategories (manageCategories).
            Use before update/delete category or subcategory to get real _ids.
            Reply only from this tool. Do not invent ids.
            """
            if access_loaded and not _allowed("adminSupport", "manageCategories"):
                return _deny("list admin support categories")
            try:
                return _as_text(_slim_categories_payload(client.list_admin_categories()))
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def create_support_category(title: str, description: str = "") -> str:
            """Create a support ticket category (admin manageCategories).
            title min 2 chars. Requires confirmation (yes) before calling.
            """
            if access_loaded and not _allowed("adminSupport", "manageCategories"):
                return _deny("create support category")
            blocked = _need_confirm()
            if blocked:
                return blocked
            payload = {"title": title.strip()}
            if description and str(description).strip():
                payload["description"] = str(description).strip()
            try:
                return _as_text(_slim_categories_payload(client.create_category(payload)))
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def update_support_category(
            category_id: str,
            title: str = "",
            description: str = "",
        ) -> str:
            """Update a support category by _id (admin).
            category_id from list_admin_support_categories / list_support_categories.
            Send only fields to change. Requires confirmation (yes).
            """
            if access_loaded and not _allowed("adminSupport", "manageCategories"):
                return _deny("update support category")
            blocked = _need_confirm()
            if blocked:
                return blocked
            payload: dict = {}
            if title and str(title).strip():
                payload["title"] = str(title).strip()
            if description is not None and str(description).strip() != "":
                payload["description"] = str(description).strip()
            if not payload:
                return _as_text(
                    {
                        "success": False,
                        "message": "No category fields were provided. Do not update.",
                    }
                )
            try:
                return _as_text(
                    _slim_categories_payload(
                        client.update_category(str(category_id).strip(), payload)
                    )
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def delete_support_category(category_id: str) -> str:
            """Delete a support category by _id (admin manageCategories).
            Requires confirmation (yes). Do not invent category_id.
            """
            if access_loaded and not _allowed("adminSupport", "manageCategories"):
                return _deny("delete support category")
            blocked = _need_confirm()
            if blocked:
                return blocked
            try:
                return _as_text(client.delete_category(str(category_id).strip()))
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def create_support_subcategory(
            category_id: str,
            title: str,
            description: str = "",
        ) -> str:
            """Create a subcategory under a category (admin).
            category_id from latest category list. title min 2 chars.
            Requires confirmation (yes).
            """
            if access_loaded and not _allowed("adminSupport", "manageCategories"):
                return _deny("create support subcategory")
            blocked = _need_confirm()
            if blocked:
                return blocked
            payload = {"title": title.strip()}
            if description and str(description).strip():
                payload["description"] = str(description).strip()
            try:
                return _as_text(
                    _slim_categories_payload(
                        client.create_subcategory(str(category_id).strip(), payload)
                    )
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def update_support_subcategory(
            subcategory_id: str,
            title: str = "",
            description: str = "",
            category_id: str = "",
        ) -> str:
            """Update a subcategory by _id (admin).
            subcategory_id from latest category list. Requires confirmation (yes).
            """
            if access_loaded and not _allowed("adminSupport", "manageCategories"):
                return _deny("update support subcategory")
            blocked = _need_confirm()
            if blocked:
                return blocked
            payload: dict = {}
            if title and str(title).strip():
                payload["title"] = str(title).strip()
            if description is not None and str(description).strip() != "":
                payload["description"] = str(description).strip()
            if category_id and str(category_id).strip():
                payload["category_id"] = str(category_id).strip()
            if not payload:
                return _as_text(
                    {
                        "success": False,
                        "message": "No subcategory fields were provided. Do not update.",
                    }
                )
            try:
                return _as_text(
                    _slim_categories_payload(
                        client.update_subcategory(str(subcategory_id).strip(), payload)
                    )
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def delete_support_subcategory(subcategory_id: str) -> str:
            """Delete a subcategory by _id (admin manageCategories).
            Requires confirmation (yes).
            """
            if access_loaded and not _allowed("adminSupport", "manageCategories"):
                return _deny("delete support subcategory")
            blocked = _need_confirm()
            if blocked:
                return blocked
            try:
                return _as_text(client.delete_subcategory(str(subcategory_id).strip()))
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.extend(
            [
                list_admin_support_categories,
                create_support_category,
                update_support_category,
                delete_support_category,
                create_support_subcategory,
                update_support_subcategory,
                delete_support_subcategory,
            ]
        )

    return tools