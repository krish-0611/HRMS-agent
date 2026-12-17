import json
import re
from datetime import date, datetime

from langchain_core.tools import tool

from core.permissions import can_access
from tools.hr_hub_upcoming_birthdays_client import HrHubUpcomingBirthdaysClient
from tools.leave_client import HrmsApiError

_UB_LIST_INTENT = re.compile(
    r"(?i)\bupcoming\s+birthdays?\b"
    r"|\b(?:show|list|view|get|see)\s+(?:(?:me|my|all|the|upcoming)\s+)*birthdays?\b(?!\s+wishes)"
    r"|\bbirthdays?\b(?!\s+wishes).{0,20}\b(?:list|show|upcoming|page)\b"
)
_UB_WRITE_INTENT = re.compile(
    r"(?i)\b(?:add|create|apply|edit|update|delete|remove)\b.{0,40}\b(?:upcoming\s+)?birthdays?\b(?!\s+wishes)"
    r"|\b(?:upcoming\s+)?birthdays?\b(?!\s+wishes).{0,40}\b(?:add|create|apply|edit|update|delete|remove)\b"
)
_PERM_DENY = "You do not have permission to view Upcoming Birthdays."
_READ_ONLY = (
    "Upcoming Birthdays is read-only. You cannot add, edit, or delete birthdays here. "
    "Date of birth is managed from employee / profile in HRMS."
)


def prepare_hr_hub_upcoming_birthdays(session: dict, message: str) -> tuple[str | None, str]:
    """Early deny without page permission; list note; refuse invent writes."""
    text = (message or "").strip()
    access = session.get("access") or {}
    access_loaded = bool(session.get("access_loaded"))
    can_view = (not access_loaded) or can_access(
        access, "upcomingBirthdays", "viewUpcomingBirthdaysPage"
    )

    if not (_UB_LIST_INTENT.search(text) or _UB_WRITE_INTENT.search(text)):
        return None, ""

    # Clear other HR Hub add flows when user switches to upcoming birthdays.
    session.pop("hr_hub_doc_old", None)
    session.pop("hr_hub_eom_has_winner", None)
    session.pop("hr_hub_eom_period", None)
    session.pop("hr_hub_fa_active", None)
    session.pop("hr_hub_fa_step", None)
    session.pop("hr_hub_mf_active", None)
    session.pop("hr_hub_mf_step", None)
    session.pop("hr_hub_vc_active", None)
    session.pop("hr_hub_vc_step", None)

    if access_loaded and not can_view:
        return _PERM_DENY, ""

    if _UB_WRITE_INTENT.search(text):
        return _READ_ONLY, (
            "Upcoming Birthdays is READ-ONLY. Do not invent create/update/delete. "
            "If the user only wanted to view, call list_upcoming_birthdays."
        )

    return None, (
        "Upcoming Birthdays LIST this turn: call list_upcoming_birthdays. "
        "Pass search/birthday_date ONLY if the user named a filter; otherwise leave empty. "
        "Reply ONLY from that latest data.items — Name, DOB, Age (if present), "
        "Position, Department, days until birthday. If items empty, say no records. "
        "Never invent people or dates. This page is read-only."
    )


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


def _parse_dob(value) -> str | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    if not text:
        return None
    # ISO / Mongo date string
    if "T" in text:
        text = text.split("T", 1)[0]
    try:
        return datetime.strptime(text[:10], "%Y-%m-%d").date().isoformat()
    except ValueError:
        return text[:32]


def _age_years(dob_iso: str | None, today: date | None = None) -> int | None:
    if not dob_iso:
        return None
    try:
        dob = datetime.strptime(dob_iso[:10], "%Y-%m-%d").date()
    except ValueError:
        return None
    ref = today or date.today()
    years = ref.year - dob.year
    if (ref.month, ref.day) < (dob.month, dob.day):
        years -= 1
    return years if years >= 0 else None


def _slim_row(row: dict) -> dict:
    if not isinstance(row, dict):
        return {}
    rid = row.get("_id") or row.get("id")
    dob = _parse_dob(row.get("dateOfBirth") or row.get("date_of_birth"))
    out = {
        "id": str(rid) if rid else None,
        "employee_name": row.get("employeeName") or row.get("employee_name"),
        "first_name": row.get("firstName") or row.get("first_name"),
        "last_name": row.get("lastName") or row.get("last_name"),
        "employee_id": row.get("employeeId") or row.get("employee_id"),
        "user_code": row.get("userCode") or row.get("user_code"),
        "date_of_birth": dob,
        "department": row.get("department"),
        "position": row.get("position"),
        "days_until_birthday": row.get("daysUntilBirthday")
        if row.get("daysUntilBirthday") is not None
        else row.get("days_until_birthday"),
        "age": _age_years(dob),
    }
    return {k: v for k, v in out.items() if v is not None and v != ""}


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


def build_hr_hub_upcoming_birthdays_tools(token: str, session: dict) -> list:
    """HR Hub Upcoming Birthdays tools — read-only list gated by page permission."""
    client = HrHubUpcomingBirthdaysClient(token)
    access = session.get("access") or {}
    access_loaded = bool(session.get("access_loaded"))

    def _can_view() -> bool:
        if not access_loaded:
            return True
        return can_access(access, "upcomingBirthdays", "viewUpcomingBirthdaysPage")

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

    tools = []
    if not _can_view():
        return tools

    @tool
    def list_upcoming_birthdays(
        search: str = "",
        birthday_date: str = "",
        page: int = 1,
        limit: int = 50,
    ) -> str:
        """List HR Hub Upcoming Birthdays (read-only timeline page).
        Show all: leave search and birthday_date EMPTY.
        Pass search or birthday_date only when the user named a filter
        (name, department, month like feb, day, etc.).
        Call AGAIN for every list question; reply ONLY from latest data.items.
        Never invent employees or dates. No create/update/delete on this page.
        """
        if access_loaded and not _can_view():
            return _deny("view upcoming birthdays")
        params: dict = {
            "page": max(int(page or 1), 1),
            "limit": min(max(int(limit or 50), 1), 100),
        }
        if search and str(search).strip():
            params["search"] = str(search).strip()[:200]
        if birthday_date and str(birthday_date).strip():
            params["birthdayDate"] = str(birthday_date).strip()[:100]
        try:
            payload = client.list_records(params)
            data = _unwrap_data(payload)
            items_raw = _extract_items(payload)
            items = [_slim_row(row) for row in items_raw if isinstance(row, dict)]
            items = [row for row in items if row]
            pagination = {}
            if isinstance(data, dict) and isinstance(data.get("pagination"), dict):
                pagination = data["pagination"]
            return _as_text(
                {
                    "success": (
                        True
                        if not isinstance(payload, dict)
                        else bool(payload.get("success", True))
                    ),
                    "message": payload.get("message") if isinstance(payload, dict) else None,
                    "data": {
                        "items": items,
                        "count": len(items),
                        "pagination": pagination,
                    },
                    "freshness": "LIVE_FROM_HRMS — reply only from this result",
                    "read_only": True,
                }
            )
        except HrmsApiError as exc:
            return _error_text(exc)

    tools.append(list_upcoming_birthdays)
    return tools
