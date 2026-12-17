import json
import re
from datetime import date

from langchain_core.tools import tool

from core.permissions import can_access
from tools.hr_hub_employee_of_month_client import (
    MONTH_NAMES,
    HrHubEmployeeOfMonthClient,
)
from tools.leave_client import HrmsApiError

_EOM_PLAIN_ADD = re.compile(
    r"(?i)\b(?:i\s+)?(?:want(?:\s+to)?\s+)?"
    r"(?:add|create|apply)\s+(?:an?\s+|the\s+|new\s+)?"
    r"(?:employee\s+of\s+(?:the\s+)?month(?:\s+records?)?|eom(?:\s+records?)?)\b"
    r"|\b(?:add|create)\s+(?:an?\s+|the\s+|new\s+)?eom\s+records?\b"
)
_EOM_NO_WINNER_ADD = re.compile(
    r"(?i)\b(?:"
    r"no\s+winner|"
    r"no\s+employee\s+(?:of\s+(?:the\s+)?)?month|"
    r"(?:add|create|apply).{0,40}no\s+winner|"
    r"employee\s+awarded\s*(?:off|no|false)\b|"
    r"turn\s+off.{0,30}(?:employee\s+)?awarded"
    r")"
)
# Explicit award only — plain "add employee of month" must still ask the gate.
_EOM_WINNER_ADD = re.compile(
    r"(?i)\b(?:"
    r"award(?:\s+an?)?\s+employee|"
    r"employee\s+awarded\s*(?:on|yes|true)\b|"
    r"has\s+winner\s*(?:yes|true|=?\s*true)"
    r")"
)
_EOM_GATE_YES = re.compile(r"^(?:yes|yeah|yep|haan|ha)\b[.!]*$", re.IGNORECASE)
_EOM_GATE_NO = re.compile(r"^(?:no|nope|nah)\b[.!]*$", re.IGNORECASE)
_EOM_PERIOD_SAME = re.compile(
    r"^(?:same|yes|yeah|yep|haan|ha|ok|okay|current|this)\b[.!]*$",
    re.IGNORECASE,
)
_EOM_PERIOD_DIFF = re.compile(
    r"^(?:different|diff|other|change|no)\b[.!]*$",
    re.IGNORECASE,
)
_EOM_WRITE_INTENT = re.compile(
    r"(?i)\b(?:"
    r"(?:add|create|apply)\s+(?:an?\s+|the\s+|new\s+)?"
    r"(?:employee\s+of\s+(?:the\s+)?month|eom)(?:\s+records?)?"
    r"|(?:add|create)\s+(?:an?\s+|the\s+|new\s+)?eom\s+records?"
    r"|no\s+winner|"
    r"award(?:\s+an?)?\s+employee|"
    r"(?:update|edit)\s+(?:an?\s+|the\s+|this\s+)?"
    r"(?:employee\s+of\s+(?:the\s+)?month|eom)(?:\s+records?)?"
    r"|delete\s+(?:all\s+)?(?:employee\s+of\s+(?:the\s+)?month|eom)(?:\s+records?)?"
    r")\b"
)
_EOM_NON_ADD = re.compile(
    r"(?i)\b(?:"
    r"(?:show|list|view|get)\s+(?:me\s+|my\s+|all\s+)*"
    r"(?:employee\s+of\s+(?:the\s+)?month|eom)(?:\s+records?)?"
    r"|delete\s+(?:all\s+)?(?:employee\s+of\s+(?:the\s+)?month|eom)(?:\s+records?)?"
    r"|(?:update|edit)\s+\S+"
    r"|(?:show|list|view|get)\s+(?:me\s+|my\s+|all\s+)*documents?"
    r"|(?:add|create|apply)\s+(?:an?\s+|the\s+|new\s+)?(?:old\s+)?documents?"
    r")\b"
)
_GATE_ASK = (
    "Employee awarded — Turn off when there is no employee of the month for this period. "
    "Do you want to award an employee for this month? (yes / no)"
)
_PERM_DENY = (
    "You do not have permission to manage Employee of the Month records."
)


def _default_period_ask(today: date | None = None) -> str:
    ref = today or date.today()
    month_name = MONTH_NAMES[ref.month]
    return (
        f"No winner (Employee awarded off). Default period is {month_name} {ref.year}. "
        "Use this month/year, or a different month/year? (same / different)"
    )


def _clear_eom_add_state(session: dict) -> None:
    session.pop("hr_hub_eom_has_winner", None)
    session.pop("hr_hub_eom_period", None)
_MONTH_ALIASES = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}


def prepare_hr_hub_eom_add(session: dict, message: str) -> tuple[str | None, str]:
    """Remember Employee-awarded yes/no for this EOM add only.

    Returns (optional early reply, prompt note). Early reply is only the gate /
    no-winner period ask — never an employee list. Later turns must not re-ask
    the gate and must not be told to re-list employees after a name is chosen.
    """
    text = (message or "").strip()
    early = None
    access = session.get("access") or {}
    access_loaded = bool(session.get("access_loaded"))
    can_eom = (not access_loaded) or can_access(
        access, "employeeOfMonth", "viewEmployeeOfMonth"
    )

    # Documents add intent must not keep a stale EOM gate.
    if re.search(
        r"(?i)\b(?:add|create|apply)\s+(?:an?\s+|the\s+|new\s+)?(?:old\s+)?documents?\b",
        text,
    ):
        _clear_eom_add_state(session)
        return None, ""

    # No permission → deny immediately on add/update/delete (and mid-add yes/no).
    # Do not open the Employee-awarded gate or collect fields.
    eom_followup = session.get("hr_hub_eom_has_winner") in ("ask", True, False) and (
        _EOM_GATE_YES.match(text)
        or _EOM_GATE_NO.match(text)
        or _EOM_PERIOD_SAME.match(text)
        or _EOM_PERIOD_DIFF.match(text)
        or session.get("hr_hub_eom_period") in ("ask", "default", "custom")
    )
    if access_loaded and not can_eom and (_EOM_WRITE_INTENT.search(text) or eom_followup):
        _clear_eom_add_state(session)
        return _PERM_DENY, ""

    if _EOM_NO_WINNER_ADD.search(text):
        session["hr_hub_eom_has_winner"] = False
        session["hr_hub_eom_period"] = "ask"
        session.pop("hr_hub_doc_old", None)
        session.pop("hr_hub_fa_active", None)
        session.pop("hr_hub_fa_step", None)
        session.pop("hr_hub_mf_active", None)
        session.pop("hr_hub_mf_step", None)
        session.pop("hr_hub_vc_active", None)
        session.pop("hr_hub_vc_step", None)
        early = _default_period_ask()
    elif _EOM_WINNER_ADD.search(text):
        session["hr_hub_eom_has_winner"] = True
        session.pop("hr_hub_eom_period", None)
        session.pop("hr_hub_doc_old", None)
        session.pop("hr_hub_fa_active", None)
        session.pop("hr_hub_fa_step", None)
        session.pop("hr_hub_mf_active", None)
        session.pop("hr_hub_mf_step", None)
        session.pop("hr_hub_vc_active", None)
        session.pop("hr_hub_vc_step", None)
        early = None
    elif _EOM_PLAIN_ADD.search(text):
        session["hr_hub_eom_has_winner"] = "ask"
        session.pop("hr_hub_eom_period", None)
        session.pop("hr_hub_doc_old", None)
        session.pop("hr_hub_fa_active", None)
        session.pop("hr_hub_fa_step", None)
        session.pop("hr_hub_mf_active", None)
        session.pop("hr_hub_mf_step", None)
        session.pop("hr_hub_vc_active", None)
        session.pop("hr_hub_vc_step", None)
        early = _GATE_ASK
    elif session.get("hr_hub_eom_has_winner") == "ask" and _EOM_GATE_YES.match(text):
        session["hr_hub_eom_has_winner"] = True
        session.pop("hr_hub_eom_period", None)
        early = None
    elif session.get("hr_hub_eom_has_winner") == "ask" and _EOM_GATE_NO.match(text):
        session["hr_hub_eom_has_winner"] = False
        session["hr_hub_eom_period"] = "ask"
        early = _default_period_ask()
    elif (
        session.get("hr_hub_eom_has_winner") is False
        and session.get("hr_hub_eom_period") == "ask"
        and _EOM_PERIOD_SAME.match(text)
    ):
        session["hr_hub_eom_period"] = "default"
        early = None
    elif (
        session.get("hr_hub_eom_has_winner") is False
        and session.get("hr_hub_eom_period") == "ask"
        and _EOM_PERIOD_DIFF.match(text)
    ):
        session["hr_hub_eom_period"] = "custom"
        early = "Please provide the month, then the year, for the No winner record."
    elif (
        session.get("hr_hub_eom_has_winner") is False
        and session.get("hr_hub_eom_period") == "ask"
        and (
            any(
                re.search(rf"(?i)\b{re.escape(alias)}\b", text)
                for alias in _MONTH_ALIASES
            )
            or re.search(r"(?i)\b(?:20\d{2})\b", text)
        )
    ):
        # User named a month/year directly instead of same/different.
        session["hr_hub_eom_period"] = "custom"
        early = None
    elif _EOM_NON_ADD.search(text):
        _clear_eom_add_state(session)

    state = session.get("hr_hub_eom_has_winner")
    period = session.get("hr_hub_eom_period")
    today = date.today()
    default_label = f"{MONTH_NAMES[today.month]} {today.year}"
    if state is True:
        note = (
            "Employee-awarded choice for THIS Employee of Month add is already YES "
            "(hasWinner=true). Do NOT ask the Employee-awarded yes/no again. "
            "Do NOT restart this add. If an employee was already chosen, do NOT show "
            "the employee list again. Continue only the next missing field "
            "(employee list only if no name yet, then month, year, reward name, amount, "
            "optional notes, then confirm). Never invent ids, names, amounts, or success."
        )
    elif state is False and period == "ask":
        note = (
            "Employee-awarded choice for THIS add is already NO (hasWinner=false / No winner). "
            "Do NOT ask employee, reward name, or amount. "
            f"Default period is {default_label}. Wait for same/different (or a new month/year). "
            "Do NOT confirm create yet. Never invent success."
        )
    elif state is False and period == "default":
        note = (
            "Employee-awarded = NO (No winner). Period is the default "
            f"{default_label} (user said same). Do NOT ask employee/reward/amount. "
            "Ask optional notes once, then confirm No winner for that period, then "
            "create_employee_of_month with has_winner=false using that month/year. "
            "If HRMS says this month already has an employee awarded, explain that API "
            "message and offer a different month/year — do not invent a workaround."
        )
    elif state is False and period == "custom":
        note = (
            "Employee-awarded = NO (No winner). User wants a different month/year. "
            "Do NOT ask employee/reward/amount. Ask month, then year (do not invent), "
            "optional notes, then confirm, then create with has_winner=false. "
            "If HRMS says this month already has an employee awarded, explain that API "
            "message — do not invent a workaround."
        )
    elif state is False:
        note = (
            "Employee-awarded choice for THIS Employee of Month add is already NO "
            "(hasWinner=false / No winner). Do NOT collect employee, reward name, or amount. "
            f"Default period may be {default_label}, but ASK same/different month/year "
            "before confirm. Never invent ids or success."
        )
    elif state == "ask":
        note = (
            "Employee-awarded gate is open for THIS Employee of Month add. "
            "Wait for yes/no before collecting employee/month fields. "
            "Do not invent hasWinner."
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


def _unwrap_data(payload):
    if not isinstance(payload, dict):
        return payload
    return payload.get("data", payload)


def _parse_month(value) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        month = int(value)
        return month if 1 <= month <= 12 else None
    text = " ".join(str(value).strip().lower().split())
    if not text:
        return None
    if text.isdigit():
        month = int(text)
        return month if 1 <= month <= 12 else None
    return _MONTH_ALIASES.get(text)


def _parse_year(value) -> int | None:
    if value is None or value == "":
        return None
    try:
        year = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    if 2020 <= year <= 2100:
        return year
    return None


def _parse_amount(value) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        amount = float(value)
        return amount if amount >= 0 else None
    text = str(value).strip().replace(",", "").replace("₹", "").replace("rs", "")
    text = text.replace("Rs.", "").replace("INR", "").strip()
    try:
        amount = float(text)
    except (TypeError, ValueError):
        return None
    return amount if amount >= 0 else None


def _truthy_has_winner(value, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("0", "false", "no", "n", "off", "no_winner", "nowinner"):
        return False
    if text in ("1", "true", "yes", "y", "on"):
        return True
    return default


def _slim_employee_row(row: dict) -> dict:
    if not isinstance(row, dict):
        return {}
    eid = row.get("_id") or row.get("id") or row.get("employeeId") or row.get("employee_id")
    first = str(row.get("firstName") or row.get("first_name") or "").strip()
    last = str(row.get("lastName") or row.get("last_name") or "").strip()
    name = f"{first} {last}".strip() or str(row.get("name") or "").strip()
    code = (
        row.get("user_code")
        or row.get("employeeCode")
        or row.get("employee_code")
        or ""
    )
    if isinstance(row.get("userId"), dict):
        code = code or row["userId"].get("user_code") or ""
    out = {
        "employee_id": str(eid) if eid else None,
        "name": name or None,
        "employee_code": str(code) if code else None,
    }
    return {k: v for k, v in out.items() if v is not None}


def _slim_eom_row(row: dict) -> dict:
    if not isinstance(row, dict):
        return {}
    rid = row.get("id") or row.get("_id")
    has_winner = row.get("hasWinner")
    if has_winner is None:
        has_winner = row.get("has_winner")
    has_winner = has_winner is not False
    month = row.get("month")
    year = row.get("year")
    month_label = ""
    try:
        month_i = int(month)
        if 1 <= month_i <= 12:
            month_label = f"{MONTH_NAMES[month_i]} {year}" if year else MONTH_NAMES[month_i]
    except (TypeError, ValueError):
        month_label = ""
    out = {
        "id": str(rid) if rid else None,
        "has_winner": has_winner,
        "employee_id": str(row["employeeId"]) if row.get("employeeId") else None,
        "employee_name": (
            "No winner"
            if not has_winner
            else (row.get("employeeName") or row.get("employee_name") or None)
        ),
        "employee_code": row.get("employeeCode") or row.get("employee_code"),
        "department": row.get("employeeDepartment") or row.get("employee_department"),
        "position": row.get("employeePosition") or row.get("employee_position"),
        "month": month,
        "year": year,
        "month_label": month_label or None,
        "reward_name": row.get("rewardName") or row.get("reward_name") or "",
        "amount": row.get("amount"),
        "reason": row.get("reason") or "",
    }
    return {k: v for k, v in out.items() if v is not None and v != ""}


def _extract_list_items(payload) -> list:
    data = _unwrap_data(payload)
    if isinstance(data, list):
        return data
    if not isinstance(data, dict):
        return []
    for key in ("user", "items", "records", "employees"):
        val = data.get(key)
        if isinstance(val, list):
            return val
    return []


def _slim_list_payload(payload, slim_fn) -> dict:
    data = _unwrap_data(payload)
    items_raw = _extract_list_items(payload)
    items = [slim_fn(row) for row in items_raw if isinstance(row, dict)]
    items = [row for row in items if row]
    pagination = {}
    if isinstance(data, dict) and isinstance(data.get("pagination"), dict):
        pagination = data["pagination"]
    out = {
        "success": True if not isinstance(payload, dict) else bool(payload.get("success", True)),
        "data": {
            "items": items,
            "count": len(items),
            "pagination": pagination,
        },
    }
    if isinstance(payload, dict) and payload.get("message"):
        out["message"] = payload.get("message")
    return out


def build_hr_hub_employee_of_month_tools(token: str, session: dict) -> list:
    """HR Hub Employee of Month tools gated by session access."""
    client = HrHubEmployeeOfMonthClient(token)
    access = session.get("access") or {}
    access_loaded = bool(session.get("access_loaded"))

    def _can_view() -> bool:
        if not access_loaded:
            return True
        return can_access(access, "employeeOfMonth", "viewEmployeeOfMonth")

    def _can_bulk() -> bool:
        if not access_loaded:
            return True
        return can_access(access, "employeeOfMonth", "deleteAllRecords")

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
        def search_employees_for_employee_of_month(
            search: str = "",
            page: int = 1,
            limit: int = 20,
        ) -> str:
            """List/search employees for Employee of Month Name field (hasWinner=true only).
            Returns employee_id (Employee Mongo _id) — required on create/update when awarding.
            CRITICAL: after Employee-awarded gate is YES, when no person named yet call with
            empty search FIRST and SHOW the live list. Never ask for a name without listing.
            Never invent employee_id. Never pick first row. Do not call for No-winner adds.
            """
            if access_loaded and not _can_view():
                return _deny("view employee of the month")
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
                payload = client.list_employees_for_eom(params)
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
                    "SHOW this employee list once and ask which employee to award. "
                    "Do not pick the first row. After the user picks a name, do NOT show "
                    "this list again (month → year → reward → amount → notes → confirm)."
                )
            elif len(items) == 1:
                slim["next_step"] = (
                    "Employee resolved. Use this row's employee_id on create/update. "
                    "Continue collecting month, year, reward_name, amount, optional notes."
                )
            elif len(items) > 1:
                slim["next_step"] = (
                    "Multiple matches — ask which employee. Do not invent an id."
                )
            return _as_text(slim)

        @tool
        def list_employee_of_month(
            search: str = "",
            month: str = "",
            year: str = "",
            employee_id: str = "",
            employee_status: str = "all",
            page: int = 1,
            limit: int = 20,
        ) -> str:
            """List HR Hub Employee of the Month records.
            Optional filters: search, month (1-12 or name), year, employee_id,
            employee_status (active|disabled|all). Default all — matches HRMS UI so
            No-winner rows and inactive-employee rows are included (active filter
            hides those). Call AGAIN for every list question; reply ONLY from latest
            result. Never invent rows. Use before edit/delete to get record id.
            No-winner rows show employee_name as 'No winner'.
            """
            if access_loaded and not _can_view():
                return _deny("view employee of the month")
            params: dict = {
                "page": max(int(page or 1), 1),
                "limit": min(max(int(limit or 20), 1), 100),
            }
            if search and str(search).strip():
                params["search"] = str(search).strip()
            month_n = _parse_month(month) if str(month or "").strip() else None
            if month_n:
                params["month"] = month_n
            year_n = _parse_year(year) if str(year or "").strip() else None
            if year_n:
                params["year"] = year_n
            if employee_id and str(employee_id).strip():
                params["employeeId"] = str(employee_id).strip()
            # Default "all" like HRMS UI — "active" would drop No-winner (null employeeId).
            status = str(employee_status or "all").strip().lower() or "all"
            if status in ("active", "disabled", "all"):
                params["employeeStatus"] = status
            try:
                payload = client.list_records(params)
                slim = _slim_list_payload(payload, _slim_eom_row)
                if isinstance(slim, dict):
                    slim["freshness"] = "LIVE_FROM_HRMS — reply only from this result"
                return _as_text(slim)
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def get_employee_of_month_by_employee(employee_id: str) -> str:
            """List Employee of Month records for one employee by employee_id from live search.
            Never invent employee_id.
            """
            if access_loaded and not _can_view():
                return _deny("view employee of the month")
            eid = str(employee_id or "").strip()
            if not eid:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "employee_id is required from "
                            "search_employees_for_employee_of_month."
                        ),
                    }
                )
            try:
                payload = client.get_by_employee(eid)
                slim = _slim_list_payload(payload, _slim_eom_row)
                if isinstance(slim, dict):
                    slim["freshness"] = "LIVE_FROM_HRMS — reply only from this result"
                return _as_text(slim)
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.extend(
            [
                search_employees_for_employee_of_month,
                list_employee_of_month,
                get_employee_of_month_by_employee,
            ]
        )

        @tool
        def create_employee_of_month(
            has_winner: bool = True,
            employee_id: str = "",
            month: str = "",
            year: str = "",
            reward_name: str = "",
            amount: str = "",
            reason: str = "",
        ) -> str:
            """Create an HR Hub Employee of the Month record (Add record).
            Match HRMS UI Employee-awarded toggle via has_winner:
            - has_winner=true: employee_id from search_employees_for_employee_of_month,
              month (1-12), year, reward_name, amount required; reason/notes optional.
            - has_winner=false (No winner): only month, year, optional reason.
              Do NOT send employee/reward/amount.
            Uniqueness is enforced by HRMS (same employee+month+year; no-winner vs awarded
            month conflicts). Confirm before calling. Never invent ids or success.
            """
            if access_loaded and not _can_view():
                return _deny("create employee of the month")
            blocked = _need_confirm()
            if blocked:
                return blocked
            winner = _truthy_has_winner(has_winner, default=True)
            month_n = _parse_month(month)
            year_n = _parse_year(year)
            if not month_n or not year_n:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "month (1-12 or month name) and year (2020-2100) are required."
                        ),
                    }
                )
            reason_text = " ".join(str(reason or "").split())
            if winner:
                eid = str(employee_id or "").strip()
                reward = " ".join(str(reward_name or "").split())
                amt = _parse_amount(amount)
                if not eid:
                    return _as_text(
                        {
                            "success": False,
                            "message": (
                                "employee_id is required from "
                                "search_employees_for_employee_of_month when awarding."
                            ),
                        }
                    )
                if not reward:
                    return _as_text(
                        {
                            "success": False,
                            "message": "reward_name is required when awarding an employee.",
                        }
                    )
                if amt is None:
                    return _as_text(
                        {
                            "success": False,
                            "message": "amount (Price) is required and must be 0 or greater.",
                        }
                    )
                payload = {
                    "hasWinner": True,
                    "employeeId": eid,
                    "month": month_n,
                    "year": year_n,
                    "rewardName": reward[:100],
                    "amount": amt,
                    "reason": reason_text[:500],
                }
            else:
                payload = {
                    "hasWinner": False,
                    "employeeId": None,
                    "month": month_n,
                    "year": year_n,
                    "rewardName": "",
                    "amount": None,
                    "reason": reason_text[:500],
                }
            try:
                result = client.create_record(payload)
                data = _unwrap_data(result)
                return _as_text(
                    {
                        "success": result.get("success") if isinstance(result, dict) else True,
                        "message": result.get("message") if isinstance(result, dict) else None,
                        "data": _slim_eom_row(data) if isinstance(data, dict) else data,
                        "action": "create",
                    }
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def update_employee_of_month(
            record_id: str,
            has_winner: bool = True,
            employee_id: str = "",
            month: str = "",
            year: str = "",
            reward_name: str = "",
            amount: str = "",
            reason: str = "",
        ) -> str:
            """Update/edit an Employee of Month record by Mongo id from the latest list.
            Full body required (same as create). If the user only said update and did not
            say what to change, do not call this — ask what to change first
            (awarded yes/no, employee, month/year, reward, amount, or notes).
            record_id: Mongo id from list_employee_of_month (field id). Never invent.
            has_winner=false clears employee/reward/amount (No winner). Confirm first.
            """
            if access_loaded and not _can_view():
                return _deny("update employee of the month")
            blocked = _need_confirm()
            if blocked:
                return blocked
            oid = str(record_id or "").strip()
            if not oid:
                return _as_text(
                    {
                        "success": False,
                        "message": "record_id is required from the latest list_employee_of_month.",
                    }
                )
            winner = _truthy_has_winner(has_winner, default=True)
            month_n = _parse_month(month)
            year_n = _parse_year(year)
            if not month_n or not year_n:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "month (1-12 or month name) and year (2020-2100) are required."
                        ),
                    }
                )
            reason_text = " ".join(str(reason or "").split())
            if winner:
                eid = str(employee_id or "").strip()
                reward = " ".join(str(reward_name or "").split())
                amt = _parse_amount(amount)
                if not eid or not reward or amt is None:
                    return _as_text(
                        {
                            "success": False,
                            "message": (
                                "When has_winner=true, employee_id, reward_name, and amount "
                                "are required (from live list / user values)."
                            ),
                        }
                    )
                payload = {
                    "hasWinner": True,
                    "employeeId": eid,
                    "month": month_n,
                    "year": year_n,
                    "rewardName": reward[:100],
                    "amount": amt,
                    "reason": reason_text[:500],
                }
            else:
                payload = {
                    "hasWinner": False,
                    "employeeId": None,
                    "month": month_n,
                    "year": year_n,
                    "rewardName": "",
                    "amount": None,
                    "reason": reason_text[:500],
                }
            try:
                result = client.update_record(oid, payload)
                data = _unwrap_data(result)
                return _as_text(
                    {
                        "success": result.get("success") if isinstance(result, dict) else True,
                        "message": result.get("message") if isinstance(result, dict) else None,
                        "data": _slim_eom_row(data) if isinstance(data, dict) else data,
                        "action": "update",
                    }
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def delete_employee_of_month(record_id: str) -> str:
            """Delete one Employee of Month record by Mongo id from the latest list.
            Requires confirmation. Never invent id.
            """
            if access_loaded and not _can_view():
                return _deny("delete employee of the month")
            blocked = _need_confirm()
            if blocked:
                return blocked
            oid = str(record_id or "").strip()
            if not oid:
                return _as_text(
                    {
                        "success": False,
                        "message": "record_id is required from the latest list_employee_of_month.",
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
                create_employee_of_month,
                update_employee_of_month,
                delete_employee_of_month,
            ]
        )

    if _can_bulk():

        @tool
        def bulk_delete_employee_of_month(record_ids: str) -> str:
            """Delete All / bulk-delete Employee of Month records.
            record_ids: comma-separated Mongo ids ONLY from list_employee_of_month
            called THIS turn for the asked filter (data.items[].id). Confirm that
            latest count first. Never invent ids. Never reuse an older chat list.
            """
            if access_loaded and not _can_bulk():
                return _deny("bulk delete employee of the month")
            blocked = _need_confirm()
            if blocked:
                return blocked
            raw = str(record_ids or "").strip()
            ids = [part.strip() for part in re.split(r"[,;\s]+", raw) if part.strip()]
            if not ids:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "record_ids required from the latest list_employee_of_month. "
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

        tools.append(bulk_delete_employee_of_month)

    return tools
