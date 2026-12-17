import json
import re
from calendar import monthrange
from datetime import date, datetime, timedelta

from langchain_core.tools import tool

from agent.state import clear_leave_request, user_stated_leave_date
from tools.leave_client import HrmsApiError, LeaveClient
from core.permissions import can_access, can_any

LEAVE_REASON_MIN = 10
_YES = re.compile(
    r"^(?:yes|yeah|yep|ok|okay|confirm|confirmed|sure|haan|ha)"
    r"(?:\s*[,!.]*)"
    r"(?:\s+(?:it\s+is\s+)?(?:confirmed|confirm|correct|right|please|go\s+ahead|do\s+it))*"
    r"\s*[.!?]*$",
    re.IGNORECASE,
)
_FIRST_HALF = re.compile(r"\b(?:first|1st)\s+half\b", re.IGNORECASE)
_SECOND_HALF = re.compile(r"\b(?:second|2nd)\s+half\b", re.IGNORECASE)
_FULL_DAY = re.compile(r"\bfull[\s-]?day\b", re.IGNORECASE)
_HOURLY = re.compile(r"\bhourly\b", re.IGNORECASE)
_HALF_DAY = re.compile(r"\bhalf[\s-]?day\b", re.IGNORECASE)
_STOP_HALF_SCAN = re.compile(
    r"\b(?:cancel|show|list|previous|my\s+leaves)\b",
    re.IGNORECASE,
)
_APPLY_ONLY = re.compile(r"\bapply\b", re.IGNORECASE)
_UPDATE_HINT = re.compile(
    r"\b(?:update|edit|change|half|full[\s-]?day|hourly)\b",
    re.IGNORECASE,
)


def _as_text(data) -> str:
    return json.dumps(data, default=str)


def _error_text(exc: HrmsApiError) -> str:
    return _as_text(
        {
            "success": False,
            "status_code": exc.status_code,
            "message": exc.message,
        }
    )


def _slim_leave_type(value):
    if not isinstance(value, dict):
        return value
    row = {}
    if "_id" in value:
        row["_id"] = value["_id"]
    if "leave_name" in value:
        row["leave_name"] = value["leave_name"]
    for key in ("order", "isPaid", "isMonthlyLeave", "monthlyAllowance", "isAccumulative"):
        if key in value:
            row[key] = value[key]
    return row


def _slim_employee(value):
    if not isinstance(value, dict):
        return value
    row = {}
    if "_id" in value:
        row["_id"] = value["_id"]
    if "firstName" in value:
        row["firstName"] = value["firstName"]
    if "lastName" in value:
        row["lastName"] = value["lastName"]
    return row


def _slim_leave_row(item):
    """Keep fields used for list / update / cancel / approve replies."""
    if not isinstance(item, dict):
        return item
    row = {}
    for key in (
        "_id",
        "reason",
        "start_date_time",
        "end_date_time",
        "leaveTimeDuration",
        "leave_status",
    ):
        if key in item:
            row[key] = item[key]
    if "leave_type_id" in item:
        row["leave_type_id"] = _slim_leave_type(item["leave_type_id"])
    if "employee_id" in item:
        row["employee_id"] = _slim_employee(item["employee_id"])
    return row


def _slim_envelope(payload, data):
    if not isinstance(payload, dict):
        return payload
    return {
        "success": payload.get("success"),
        "message": payload.get("message"),
        "data": data,
    }


def _slim_leave_types_payload(payload):
    if not isinstance(payload, dict):
        return payload
    data = payload.get("data")
    if isinstance(data, list):
        slim = [_slim_leave_type(x) if isinstance(x, dict) else x for x in data]
        return _slim_envelope(payload, slim)
    if isinstance(data, dict):
        items = data.get("items") or data.get("leaveTypes")
        if isinstance(items, list):
            slim_items = [_slim_leave_type(x) if isinstance(x, dict) else x for x in items]
            return _slim_envelope(payload, slim_items)
    return {
        "success": payload.get("success"),
        "message": payload.get("message"),
        "data": data,
    }


def _slim_my_leaves_payload(payload):
    if not isinstance(payload, dict):
        return payload
    data = payload.get("data")
    if isinstance(data, list):
        return _slim_envelope(payload, [_slim_leave_row(x) for x in data])
    return {
        "success": payload.get("success"),
        "message": payload.get("message"),
        "data": data,
    }


def _slim_leave_requests_payload(payload):
    if not isinstance(payload, dict):
        return payload
    data = payload.get("data")
    if not isinstance(data, dict):
        return {
            "success": payload.get("success"),
            "message": payload.get("message"),
            "data": data,
        }
    slim_data = {}
    if "counts" in data:
        slim_data["counts"] = data.get("counts")
    items = data.get("items")
    if isinstance(items, list):
        slim_data["items"] = [_slim_leave_row(x) for x in items]
    return _slim_envelope(payload, slim_data)


def _slim_leave_write_payload(payload):
    """apply / update / cancel / delete / status — keep success clocks + ids."""
    if not isinstance(payload, dict):
        return payload
    data = payload.get("data")
    if isinstance(data, dict):
        return _slim_envelope(payload, _slim_leave_row(data))
    return {
        "success": payload.get("success"),
        "message": payload.get("message"),
        "data": data,
    }


def _date_part(value: str) -> str:
    match = re.match(r"(\d{2}-\d{2}-\d{4})", (value or "").strip())
    return match.group(1) if match else ""


def _past_leave_message(value: str, action: str) -> str:
    day = _date_part(value)
    if not day:
        return ""
    try:
        leave_day = datetime.strptime(day, "%d-%m-%Y").date()
    except ValueError:
        return ""
    if leave_day < date.today():
        return (
            f"Leave cannot be {action} for a past date ({day}). "
            "Choose today or a future date."
        )
    return ""


def _hhmm(value: str) -> str:
    match = re.match(r"^(\d{1,2}):(\d{2})", (value or "").strip())
    if not match:
        return ""
    return f"{int(match.group(1)):02d}:{match.group(2)}"


def _minutes(value: str) -> int | None:
    clock = _hhmm(value)
    if not clock:
        return None
    hour, minute = clock.split(":")
    return int(hour) * 60 + int(minute)


def _add_days(day: str, days: int) -> str:
    parsed = datetime.strptime(day, "%d-%m-%Y")
    return (parsed + timedelta(days=days)).strftime("%d-%m-%Y")


def _breakpoint(shift_start: str, half_minutes: int) -> str:
    start = _minutes(shift_start)
    if start is None:
        return ""
    total = (start + half_minutes) % (24 * 60)
    return f"{total // 60:02d}:{total % 60:02d}"


def _half_minutes(value) -> int:
    try:
        minutes = int(value)
    except (TypeError, ValueError):
        return 240
    return minutes if minutes > 0 else 240


def _rows(payload) -> list:
    data = payload.get("data") if isinstance(payload, dict) else payload
    if isinstance(data, dict):
        data = data.get("items") or data.get("shifts") or []
    return data if isinstance(data, list) else []


def _usable_shift(raw) -> dict | None:
    if not isinstance(raw, dict) or raw.get("is_deleted"):
        return None
    start = _hhmm(str(raw.get("startTime") or ""))
    end = _hhmm(str(raw.get("endTime") or ""))
    if not start or not end:
        return None
    if isinstance(raw.get("crossesMidnight"), bool):
        crosses = raw["crossesMidnight"]
    else:
        start_minutes = _minutes(start)
        end_minutes = _minutes(end)
        crosses = start_minutes is not None and end_minutes is not None and end_minutes < start_minutes
    return {
        "startTime": start,
        "endTime": end,
        "breakStartTime": _hhmm(str(raw.get("breakStartTime") or "")) or None,
        "breakEndTime": _hhmm(str(raw.get("breakEndTime") or "")) or None,
        "crossesMidnight": crosses,
        "halfDayMinutes": _half_minutes(raw.get("halfDayMinutes")),
    }


def _user_id_from_employee(item: dict) -> str:
    """Admin leave create needs User Mongo _id (employee.userId._id)."""
    user = item.get("userId")
    if isinstance(user, dict) and user.get("_id"):
        return str(user["_id"])
    if user is not None and not isinstance(user, dict):
        return str(user)
    return ""


def _employee_mongo_id(item: dict) -> str:
    if item.get("_id"):
        return str(item["_id"])
    return ""


def _slim_employee_for_leave(item):
    """Slim employee row for admin apply-for-other (name → user_id + employee_id)."""
    if not isinstance(item, dict):
        return item
    user_id = _user_id_from_employee(item)
    employee_id = _employee_mongo_id(item)
    first = str(item.get("firstName") or "").strip()
    last = str(item.get("lastName") or "").strip()
    name = f"{first} {last}".strip()
    row = {}
    if user_id:
        row["user_id"] = user_id
    if employee_id:
        row["employee_id"] = employee_id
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


def _slim_employees_for_leave_payload(payload):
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
        _slim_employee_for_leave(x)
        for x in items
        if isinstance(x, dict) and _user_id_from_employee(x)
    ]
    return {
        "success": payload.get("success"),
        "message": payload.get("message"),
        "data": {"items": slim, "count": len(slim)},
    }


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


def _resolve_shift(client: LeaveClient, employee_id: str = "") -> dict | None:
    """Resolve shift for self (profile) or another employee (GET employee by id)."""
    eid = str(employee_id or "").strip()
    if eid:
        try:
            payload = client.get_employee(eid)
        except HrmsApiError:
            payload = None
        data = payload.get("data") if isinstance(payload, dict) else {}
        if isinstance(data, dict):
            shift = data.get("shiftId") or data.get("shift")
            usable = _usable_shift(shift)
            if usable:
                return usable

    profile = client.get_profile()
    data = profile.get("data") if isinstance(profile, dict) else {}
    employment = data.get("current_employment") if isinstance(data, dict) else None
    shift = employment.get("shift") if isinstance(employment, dict) else None
    usable = _usable_shift(shift)
    if usable:
        return usable

    options = client.get_shift_options()
    for row in _rows(options):
        if isinstance(row, dict) and str(row.get("code") or "").strip().lower() == "day":
            return _usable_shift(row)
    return None


def _clocks_cross(start: str, end: str) -> bool:
    start_minutes = _minutes(start)
    end_minutes = _minutes(end)
    return start_minutes is not None and end_minutes is not None and end_minutes < start_minutes


def _normalize_day_shift_end(shift_start: str, shift_end: str, crosses: bool) -> str:
    if crosses or not _clocks_cross(shift_start, shift_end):
        return shift_end
    hour = int(shift_end.split(":")[0])
    if 1 <= hour < 12:
        return f"{hour + 12:02d}:{shift_end.split(':')[1]}"
    return shift_end


def _full_day_times(start_date_time: str, end_date_time: str, shift: dict | None):
    if not shift:
        return None
    start_day = _date_part(start_date_time) or _date_part(end_date_time)
    end_day = _date_part(end_date_time) or start_day
    if not start_day:
        return start_date_time, end_date_time
    crosses = bool(shift.get("crossesMidnight"))
    shift_end = _normalize_day_shift_end(shift["startTime"], shift["endTime"], crosses)

    # Half→full often reuses the previous overnight half window
    # (e.g. 27 18:30 → 28 03:30). That is ONE leave day, not a multi-day
    # full leave. Collapse before applying crossesMidnight (+1), or we get
    # 27→29 and the UI shows "3 Days".
    if end_day != start_day:
        try:
            gap = (
                datetime.strptime(end_day, "%d-%m-%Y").date()
                - datetime.strptime(start_day, "%d-%m-%Y").date()
            ).days
        except ValueError:
            gap = None
        start_clock = ""
        end_clock = ""
        if " " in (start_date_time or ""):
            start_clock = _hhmm(start_date_time.split()[-1])
        if " " in (end_date_time or ""):
            end_clock = _hhmm(end_date_time.split()[-1])
        overnight_same_leave = gap == 1 and (
            crosses
            or (
                start_clock
                and end_clock
                and _minutes(end_clock) is not None
                and _minutes(start_clock) is not None
                and _minutes(end_clock) < _minutes(start_clock)
            )
        )
        if overnight_same_leave:
            end_day = start_day

    if crosses:
        end_day = _add_days(end_day, 1)
    return f"{start_day} {shift['startTime']}", f"{end_day} {shift_end}"


def _half_day_times(start_date_time: str, end_date_time: str, duration: str, shift: dict | None):
    if duration not in ("first_half", "second_half"):
        return start_date_time, end_date_time
    if not shift:
        return None

    day = _date_part(start_date_time) or _date_part(end_date_time)
    if not day:
        return start_date_time, end_date_time

    shift_start = shift["startTime"]
    shift_end = shift["endTime"]
    half_minutes = shift["halfDayMinutes"]
    has_break = bool(shift.get("breakStartTime") and shift.get("breakEndTime"))
    first_end = shift["breakStartTime"] if has_break else _breakpoint(shift_start, half_minutes)
    second_start = shift["breakEndTime"] if has_break else _breakpoint(shift_start, half_minutes)
    if not first_end or not second_start:
        return None

    start_minutes = _minutes(shift_start)
    first_end_crosses = _minutes(first_end) < start_minutes or (
        not has_break and start_minutes is not None and start_minutes + half_minutes >= 24 * 60
    )
    second_start_crosses = _minutes(second_start) < start_minutes

    if duration == "first_half":
        end_day = _add_days(day, 1) if first_end_crosses else day
        return f"{day} {shift_start}", f"{end_day} {first_end}"

    start_day = _add_days(day, 1) if second_start_crosses else day
    end_day = _add_days(day, 1) if shift.get("crossesMidnight") else day
    return f"{start_day} {second_start}", f"{end_day} {shift_end}"


def half_clock_note(token: str, duration: str) -> str:
    """Clock sentence for the chosen half, from the employee shift."""
    label = "first half" if duration == "first_half" else "second half"
    try:
        shift = _resolve_shift(LeaveClient(token))
    except HrmsApiError as exc:
        return f"Shift lookup failed: {exc.message}. Do not confirm and do not apply."
    if not shift:
        return (
            "No employee shift was found and the Day Shift is missing. "
            "Do not confirm and do not apply."
        )
    window = _half_day_times("01-01-2026 00:00", "01-01-2026 00:00", duration, shift)
    if not window:
        return "Half-day time could not be calculated from the shift. Do not confirm and do not apply."
    start_time = window[0].split()[1]
    end_day, end_time = window[1].split()
    end_label = f"{end_time} on the next date" if end_day != "01-01-2026" else end_time
    return (
        f"This employee's {label} is {start_time} to {end_label}. "
        "Confirm these clocks only. Do not invent other half-day clocks."
    )


def full_clock_note(token: str) -> str:
    """Clock sentence for a full day, from the employee shift."""
    try:
        shift = _resolve_shift(LeaveClient(token))
    except HrmsApiError as exc:
        return f"Shift lookup failed: {exc.message}. Do not confirm and do not apply."
    if not shift:
        return (
            "No employee shift was found and the Day Shift is missing. "
            "Do not confirm and do not apply."
        )
    window = _full_day_times("01-01-2026 00:00", "01-01-2026 00:00", shift)
    if not window:
        return "Full-day time could not be calculated from the shift. Do not confirm and do not apply."
    start_time = window[0].split()[1]
    end_day, end_time = window[1].split()
    end_label = f"{end_time} on the next date" if end_day != "01-01-2026" else end_time
    return (
        f"This employee's full day is {start_time} to {end_label}. "
        "Confirm these clocks only. Do not invent other full-day clocks."
    )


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


def _match_half_in_text(text: str) -> str:
    """Return the half named in text. If both appear, keep the last one."""
    first = _FIRST_HALF.search(text or "")
    second = _SECOND_HALF.search(text or "")
    if first and second:
        return "second_half" if second.start() >= first.start() else "first_half"
    if first:
        return "first_half"
    if second:
        return "second_half"
    return ""


def _match_duration_in_text(text: str) -> str:
    """Return the last duration named in text: first_half, second_half, full_day, or hourly."""
    matches: list[tuple[int, str]] = []
    for match in _FIRST_HALF.finditer(text or ""):
        matches.append((match.start(), "first_half"))
    for match in _SECOND_HALF.finditer(text or ""):
        matches.append((match.start(), "second_half"))
    for match in _FULL_DAY.finditer(text or ""):
        matches.append((match.start(), "full_day"))
    for match in _HOURLY.finditer(text or ""):
        matches.append((match.start(), "hourly"))
    if not matches:
        return ""
    matches.sort(key=lambda item: item[0])
    return matches[-1][1]


def _recent_half_choice(session: dict) -> str:
    """Find first/second half from this update turn, not only the last reason line."""
    for message in reversed(session.get("messages") or []):
        if message.__class__.__name__ != "HumanMessage":
            continue
        text = _message_text(message)
        if not text or _YES.fullmatch(text):
            continue
        choice = _match_half_in_text(text)
        if choice:
            return choice
        if _STOP_HALF_SCAN.search(text):
            break
        if _APPLY_ONLY.search(text) and not _UPDATE_HINT.search(text):
            break
    return ""


def _recent_duration_intent(session: dict) -> str:
    """Find duration change intent from this update turn when the tool arg is empty."""
    for message in reversed(session.get("messages") or []):
        if message.__class__.__name__ != "HumanMessage":
            continue
        text = _message_text(message)
        if not text or _YES.fullmatch(text):
            continue
        duration = _match_duration_in_text(text)
        if duration:
            return duration
        if _HALF_DAY.search(text) and not _match_half_in_text(text):
            return ""
        if _STOP_HALF_SCAN.search(text):
            break
        if _APPLY_ONLY.search(text) and not _UPDATE_HINT.search(text):
            break
    return ""


def _recent_user_stated_leave_date(session: dict) -> bool:
    """True if this apply turn already has a user-named leave date (not invented).

    Clock times alone do not count. Stops at list/cancel or the apply start line
    so an older leave's date is never reused.
    """
    if (session.get("leave_request") or {}).get("has_leave_date"):
        return True
    for message in reversed(session.get("messages") or []):
        if message.__class__.__name__ != "HumanMessage":
            continue
        text = _message_text(message)
        if not text or _YES.fullmatch(text):
            continue
        if user_stated_leave_date(text):
            return True
        if _STOP_HALF_SCAN.search(text):
            break
        if _APPLY_ONLY.search(text) or _FULL_DAY.search(text) or _HOURLY.search(text) or _HALF_DAY.search(text):
            break
    return False


def _missing_leave_date_payload() -> str:
    return _as_text(
        {
            "success": False,
            "message": (
                "Leave date is missing for this request. "
                "Ask the user for the leave date (today, tomorrow, or a calendar date). "
                "Do not invent or default to today's date. "
                "Do not ask for confirmation again until the date is set. "
                "Do not apply."
            ),
        }
    )


def _dashboard_leave_range(today: date | None = None) -> tuple[str, str]:
    """HRMS leave page window: first day of this month through last day of next month."""
    today = today or date.today()
    start = today.replace(day=1)
    next_month = 1 if start.month == 12 else start.month + 1
    next_year = start.year + 1 if start.month == 12 else start.year
    end = date(next_year, next_month, monthrange(next_year, next_month)[1])
    return start.isoformat(), end.isoformat()


def build_leave_tools(token: str, user_id: str, session: dict):
    """Leave tools gated by session access when access_loaded is true."""
    client = LeaveClient(token)
    access = session.get("access") or {}
    access_loaded = bool(session.get("access_loaded"))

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

    def _allowed(module: str, permission: str) -> bool:
        if not access_loaded:
            return True
        return can_access(access, module, permission)

    def _need_confirm() -> str | None:
        """Block write tools until the user sends a clear yes this turn."""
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

    def _shift_window(
        start_date_time: str,
        end_date_time: str,
        duration: str,
        action: str,
        employee_id: str = "",
    ):
        if duration not in ("first_half", "second_half", "full_day"):
            return start_date_time, end_date_time, ""
        try:
            shift = _resolve_shift(client, employee_id=employee_id)
        except HrmsApiError as exc:
            return None, None, _error_text(exc)
        if not shift:
            return None, None, _as_text(
                {
                    "success": False,
                    "message": (
                        "No employee shift was found and the Day Shift is missing. "
                        f"Do not {action}."
                    ),
                }
            )
        if duration == "full_day":
            window = _full_day_times(start_date_time, end_date_time, shift)
            failed = "Full-day time could not be calculated from the shift."
        else:
            window = _half_day_times(start_date_time, end_date_time, duration, shift)
            failed = "Half-day time could not be calculated from the shift."
        if not window:
            return None, None, _as_text(
                {
                    "success": False,
                    "message": f"{failed} Do not {action}.",
                }
            )
        return window[0], window[1], ""

    @tool
    def get_leave_types() -> str:
        """Get all leave types. Use the returned _id as leave_type_id when applying leave.
        Also use before update/delete leave type to resolve the leave type _id.
        """
        if access_loaded and not can_any(
            access,
            [
                ("employeeLeave", "createLeaveRequest"),
                ("employeeLeave", "updateOwnLeave"),
                ("leaveType", "viewLeaveType"),
                ("leaveType", "addLeaveType"),
                ("leaveType", "updateLeaveType"),
                ("leaveType", "deleteLeaveType"),
                ("adminLeave", "viewLeaveRequests"),
            ],
        ):
            return _deny("view leave types")
        try:
            return _as_text(_slim_leave_types_payload(client.get_leave_types()))
        except HrmsApiError as exc:
            return _error_text(exc)

    @tool
    def create_leave_type(
        leave_name: str,
        is_paid: bool = True,
        is_monthly_leave: bool = False,
        monthly_allowance: float = 1,
        is_accumulative: bool = False,
    ) -> str:
        """Create a company leave type (admin leaveType.addLeaveType).
        leave_name: exact name the user wants (required). Order is assigned by HRMS if omitted.
        Optional flags: is_paid, is_monthly_leave, monthly_allowance, is_accumulative.
        Requires confirmation (yes). Do not invent leave type names after create — re-call get_leave_types.
        """
        if access_loaded and not _allowed("leaveType", "addLeaveType"):
            return _deny("create leave type")
        blocked = _need_confirm()
        if blocked:
            return blocked
        name = str(leave_name or "").strip()
        if not name:
            return _as_text(
                {
                    "success": False,
                    "message": "leave_name is required. Do not create the leave type.",
                }
            )
        payload = {
            "leave_name": name,
            "isPaid": bool(is_paid),
            "isMonthlyLeave": bool(is_monthly_leave),
            "monthlyAllowance": float(monthly_allowance),
            "isAccumulative": bool(is_accumulative),
        }
        try:
            return _as_text(_slim_leave_types_payload(client.create_leave_type(payload)))
        except HrmsApiError as exc:
            return _error_text(exc)

    @tool
    def update_leave_type(leave_type_id: str, leave_name: str) -> str:
        """Update/rename a leave type by _id (admin leaveType.updateLeaveType).
        leave_type_id must be _id from the latest get_leave_types. Never invent an id.
        leave_name: new name (required by HRMS). Requires confirmation (yes).
        If more than one type matches the user's words, list them and ask which one.
        """
        if access_loaded and not _allowed("leaveType", "updateLeaveType"):
            return _deny("update leave type")
        blocked = _need_confirm()
        if blocked:
            return blocked
        type_id = str(leave_type_id or "").strip()
        name = str(leave_name or "").strip()
        if not type_id or not name:
            return _as_text(
                {
                    "success": False,
                    "message": (
                        "leave_type_id and leave_name are required. "
                        "Call get_leave_types for a real _id. Do not update."
                    ),
                }
            )
        try:
            return _as_text(
                _slim_leave_types_payload(
                    client.update_leave_type(type_id, {"leave_name": name})
                )
            )
        except HrmsApiError as exc:
            return _error_text(exc)

    @tool
    def delete_leave_type(leave_type_id: str) -> str:
        """Delete a leave type by _id (admin leaveType.deleteLeaveType).
        leave_type_id from the latest get_leave_types. Never invent an id. Never use a row number.
        Requires confirmation (yes). If more than one match, ask which one first.
        """
        if access_loaded and not _allowed("leaveType", "deleteLeaveType"):
            return _deny("delete leave type")
        blocked = _need_confirm()
        if blocked:
            return blocked
        type_id = str(leave_type_id or "").strip()
        if not type_id:
            return _as_text(
                {
                    "success": False,
                    "message": (
                        "leave_type_id is required from get_leave_types. Do not delete."
                    ),
                }
            )
        try:
            return _as_text(client.delete_leave_type(type_id))
        except HrmsApiError as exc:
            return _error_text(exc)

    @tool
    def list_my_leaves(
        status: str = "",
        start_date: str = "",
        end_date: str = "",
    ) -> str:
        """List the logged-in employee's leaves.
        status is optional: pending, approved, rejected, cancelled, or empty for all.
        start_date and end_date are optional YYYY-MM-DD.
        If either date is empty, the tool uses this month through next month from today's date.
        Pass both dates only when the user names a specific month or an exact date range.
        """
        if not _allowed("employeeLeave", "viewOwnLeave"):
            return _deny("view leaves")
        if not start_date or not end_date:
            start_date, end_date = _dashboard_leave_range()
        params = {
            "start_date": start_date,
            "end_date": end_date,
        }
        if status:
            params["status"] = status
        try:
            return _as_text(_slim_my_leaves_payload(client.list_my_leaves(user_id, params=params)))
        except HrmsApiError as exc:
            return _error_text(exc)

    @tool
    def apply_leave(
        leave_type_id: str,
        reason: str,
        start_date_time: str,
        end_date_time: str,
        leave_time_duration: str = "full_day",
    ) -> str:
        """Apply leave for the logged-in employee ONLY (own leave).
        For another employee use admin_apply_leave when that tool is allowed.
        Dates must be DD-MM-YYYY HH:mm from a leave day the USER named
        (today/tomorrow or a calendar date). Never invent or default to today.
        Clock times alone are not a leave date.
        leave_time_duration: full_day, first_half, second_half, or hourly.
        For first_half and second_half, pass the date. The tool sets the clock from the employee shift.
        If the user did not say first half or second half, this tool does not apply.
        For full_day, pass the requested dates. The tool sets the clock from the employee shift.
        Hourly keeps the times you pass.
        Uses only the leave type and reason the user gave in this request.
        Reason length is checked in this tool. Do not rewrite the user's reason.
        """
        if not _allowed("employeeLeave", "createLeaveRequest"):
            return _deny("apply leave")
        blocked = _need_confirm()
        if blocked:
            return blocked
        request = session.setdefault("leave_request", {})
        # Prefer session draft; fall back to tool args so first "yes" still applies
        # when the model already confirmed type/reason but session draft was empty.
        chosen_type_id = str(request.get("leave_type_id") or leave_type_id or "").strip()
        chosen_reason = str(request.get("reason") or reason or "").strip()
        chosen_half = str(request.get("leave_time_duration") or "").strip()
        if chosen_type_id and not str(request.get("leave_type_id") or "").strip():
            request["leave_type_id"] = chosen_type_id
            request["active"] = True
        if chosen_reason and not str(request.get("reason") or "").strip():
            request["reason"] = chosen_reason
            request["active"] = True

        if request.get("needs_half") and chosen_half not in ("first_half", "second_half"):
            request["active"] = True
            request["awaiting"] = "half"
            return _as_text(
                {
                    "success": False,
                    "message": (
                        "Half day is not chosen for this request. "
                        "Ask the user to choose first half or second half. "
                        "Do not guess, do not ask for yes again, and do not apply."
                    ),
                }
            )
        if not chosen_type_id:
            request["active"] = True
            request["awaiting"] = "type"
            return _as_text(
                {
                    "success": False,
                    "message": (
                        "Leave type is missing for this request. "
                        "Ask the user to choose a leave type from the live leave-type list. "
                        "Do not ask for confirmation again until type and reason are set. "
                        "Do not apply."
                    ),
                }
            )
        if not chosen_reason:
            request["active"] = True
            request["awaiting"] = "reason"
            return _as_text(
                {
                    "success": False,
                    "message": (
                        "Leave reason is missing for this request. "
                        "Ask only for the reason. "
                        "Do not ask for confirmation again until reason is set. "
                        "Do not apply."
                    ),
                }
            )
        if len(chosen_reason) < LEAVE_REASON_MIN:
            request["active"] = True
            request["awaiting"] = "reason"
            return _as_text(
                {
                    "success": False,
                    "message": (
                        f"Leave reason is too short ({len(chosen_reason)} characters). "
                        f"It must be at least {LEAVE_REASON_MIN} characters. "
                        "Ask the user for a longer reason. "
                        "Do not ask for confirmation again until reason is long enough. "
                        "Do not apply."
                    ),
                }
            )
        if not _recent_user_stated_leave_date(session):
            request["active"] = True
            request["awaiting"] = "date"
            return _missing_leave_date_payload()

        for value in (start_date_time, end_date_time):
            past = _past_leave_message(value, "applied")
            if past:
                return _as_text(
                    {
                        "success": False,
                        "message": f"{past} Do not apply.",
                    }
                )

        duration = chosen_half if request.get("needs_half") else leave_time_duration
        start_date_time, end_date_time, shift_error = _shift_window(
            start_date_time,
            end_date_time,
            duration,
            "apply",
        )
        if shift_error:
            return shift_error
        payload = {
            "user_id": user_id,
            "leave_type_id": chosen_type_id,
            "reason": chosen_reason,
            "start_date_time": start_date_time,
            "end_date_time": end_date_time,
            "leaveTimeDuration": duration,
        }
        try:
            result = client.apply_leave(payload)
        except HrmsApiError as exc:
            return _error_text(exc)
        clear_leave_request(session)
        return _as_text(_slim_leave_write_payload(result))

    @tool
    def update_leave(
        leave_id: str,
        reason: str = "",
        start_date_time: str = "",
        end_date_time: str = "",
        leave_type_id: str = "",
        leave_time_duration: str = "",
    ) -> str:
        """Update an existing leave by leave_id. Send only the fields that should change.
        Use this for ANY duration change on an existing leave (full_day, first_half,
        second_half, hourly, multi-day). Do not use apply_leave and do not cancel first.
        leave_id must be that leave's _id from the latest list_my_leaves.
        Duration can change freely: full_day, first_half, second_half, or hourly.
        If leave_time_duration is first_half or second_half, pass a date. The tool sets shift clocks.
        If leave_time_duration is full_day for a single leave date, pass that SAME date
        for start_date_time and end_date_time (DD-MM-YYYY). Do not reuse the previous
        half-day overnight end date (next morning) — that wrongly becomes multi-day.
        For a real multi-day full leave, pass the real start date and end date.
        If leave_time_duration is hourly, pass the start and end date-times the user gave.
        Do not change duration by sending only the reason.
        """
        if not _allowed("employeeLeave", "updateOwnLeave"):
            return _deny("update leave")
        blocked = _need_confirm()
        if blocked:
            return blocked
        duration = str(leave_time_duration or "").strip()
        if not duration:
            duration = _recent_duration_intent(session)

        if duration in ("first_half", "second_half"):
            said = _recent_half_choice(session)
            if said != duration:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "Half day is not chosen for this update. "
                            "Ask the user to choose first half or second half. "
                            "Do not guess and do not update."
                        ),
                    }
                )
            if not (start_date_time or end_date_time):
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "Half-day update needs the leave date. "
                            "Pass start_date_time or end_date_time. "
                            "Do not update only the reason."
                        ),
                    }
                )
            start_date_time, end_date_time, shift_error = _shift_window(
                start_date_time,
                end_date_time,
                duration,
                "update",
            )
            if shift_error:
                return shift_error
        elif duration == "full_day":
            if not (start_date_time or end_date_time):
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "Full-day update needs the leave date. "
                            "Pass start_date_time and end_date_time for that date. "
                            "Do not update only the reason. Do not claim full day yet."
                        ),
                    }
                )
            # If LLM reused second_half overnight end (next morning), collapse to the
            # leave day before shift clocks. Real multi-day full leaves (gap>=1 with
            # daytime end >= start) stay unchanged; _full_day_times also guards this.
            leave_day = _date_part(start_date_time) or _date_part(end_date_time)
            end_day = _date_part(end_date_time) or leave_day
            if leave_day and end_day and end_day != leave_day:
                try:
                    gap = (
                        datetime.strptime(end_day, "%d-%m-%Y").date()
                        - datetime.strptime(leave_day, "%d-%m-%Y").date()
                    ).days
                except ValueError:
                    gap = None
                start_clock = (
                    _hhmm(start_date_time.split()[-1])
                    if " " in (start_date_time or "")
                    else ""
                )
                end_clock = (
                    _hhmm(end_date_time.split()[-1])
                    if " " in (end_date_time or "")
                    else ""
                )
                overnight_residue = gap == 1 and (
                    (
                        start_clock
                        and end_clock
                        and _minutes(end_clock) is not None
                        and _minutes(start_clock) is not None
                        and _minutes(end_clock) < _minutes(start_clock)
                    )
                    or (not start_clock and not end_clock)
                )
                if overnight_residue:
                    end_day = leave_day
            if leave_day:
                start_date_time = f"{leave_day} 00:00"
                end_date_time = f"{(end_day or leave_day)} 00:00"
            start_date_time, end_date_time, shift_error = _shift_window(
                start_date_time,
                end_date_time,
                duration,
                "update",
            )
            if shift_error:
                return shift_error
        elif duration == "hourly":
            if not start_date_time or not end_date_time:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "Hourly update needs start_date_time and end_date_time. "
                            "Ask for the start and end clock times. "
                            "Do not update only the reason."
                        ),
                    }
                )

        for value in (start_date_time, end_date_time):
            past = _past_leave_message(value, "updated")
            if past:
                return _as_text(
                    {
                        "success": False,
                        "message": f"{past} Do not update.",
                    }
                )

        payload = {}
        if reason:
            cleaned_reason = reason.strip()
            if len(cleaned_reason) < LEAVE_REASON_MIN:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            f"Leave reason is too short ({len(cleaned_reason)} characters). "
                            f"It must be at least {LEAVE_REASON_MIN} characters. "
                            "Ask the user for a longer reason. Do not update."
                        ),
                    }
                )
            payload["reason"] = cleaned_reason
        if start_date_time:
            payload["start_date_time"] = start_date_time
        if end_date_time:
            payload["end_date_time"] = end_date_time
        if leave_type_id:
            payload["leave_type_id"] = leave_type_id
        if duration:
            payload["leaveTimeDuration"] = duration
        if not payload:
            return _as_text(
                {
                    "success": False,
                    "message": "No update fields were provided. Do not update.",
                }
            )
        try:
            return _as_text(_slim_leave_write_payload(client.update_leave(leave_id, payload)))
        except HrmsApiError as exc:
            return _error_text(exc)

    @tool
    def cancel_leave(leave_id: str) -> str:
        """Cancel a leave by leave_id. Status becomes cancelled.
        Use only when the user asks to cancel. Do not use this for delete requests.
        """
        if not _allowed("employeeLeave", "cancelOwnLeave"):
            return _deny("cancel leave")
        blocked = _need_confirm()
        if blocked:
            return blocked
        try:
            return _as_text(_slim_leave_write_payload(client.cancel_leave(leave_id)))
        except HrmsApiError as exc:
            return _error_text(exc)

    @tool
    def delete_leave(leave_id: str) -> str:
        """Delete a leave by leave_id (DELETE API). Use only when the user asks to delete.
        Do not use cancel_leave for delete requests.
        Own leave: leave_id from the latest list_my_leaves result.
        Another employee's leave (when adminLeave.updateLeaveBalance is allowed):
        leave_id from the latest list_leave_requests result (any status: pending/approved/rejected).
        If more than one leave matches the user's words, ask which one first; do not pick one yourself.
        Permissions come from session access flags, not from the role name.
        """
        if access_loaded and not can_any(
            access,
            [
                ("employeeLeave", "updateOwnLeave"),
                ("adminLeave", "updateLeaveBalance"),
            ],
        ):
            return _deny("delete leave")
        blocked = _need_confirm()
        if blocked:
            return blocked
        try:
            return _as_text(_slim_leave_write_payload(client.delete_leave(leave_id)))
        except HrmsApiError as exc:
            return _error_text(exc)

    @tool
    def list_leave_requests(
        status: str = "pending",
        start_date: str = "",
        end_date: str = "",
        search: str = "",
        page: int = 1,
        limit: int = 50,
    ) -> str:
        """List organization/team leave requests (admin leave page).
        Use for pending counts, team leave lists, approved/rejected filters.
        status: pending, approved, rejected, cancelled, or all.
        Default status is pending.
        start_date and end_date are optional YYYY-MM-DD.
        For pending-only questions, pass status=pending.
        For "currently on leave" / "today on leave" / now on leave: pass status=approved
        and start_date=end_date=today's date (YYYY-MM-DD). Reply only with today's rows
        (HRMS yellow Today's Leave). Do not use a wide month range for currently/today.
        For plain "all approved" without currently/today, use approved (+ optional range).
        Reply using data.counts and data.items from the result. Do not invent totals.
        """
        if not _allowed("adminLeave", "viewLeaveRequests"):
            return _deny("view leave requests")
        params: dict = {
            "page": page or 1,
            "limit": limit or 50,
        }
        cleaned_status = (status or "pending").strip().lower()
        if cleaned_status and cleaned_status != "all":
            params["status"] = cleaned_status
        if start_date and end_date:
            params["start_date"] = start_date
            params["end_date"] = end_date
        if search:
            params["search"] = search
        try:
            return _as_text(_slim_leave_requests_payload(client.list_leave_requests(params=params)))
        except HrmsApiError as exc:
            return _error_text(exc)

    @tool
    def update_leave_status(
        leave_id: str,
        leave_status: str,
        admin_comment: str = "",
    ) -> str:
        """Approve or reject a leave request by leave_id.
        leave_status must be approved or rejected (or pending/cancelled if explicitly asked).
        leave_id must be the _id from the latest list_leave_requests result.
        If the user named an employee who has more than one matching leave, do not call this
        tool until the user chooses one leave (date / type). Never pick the first match yourself.
        """
        if not _allowed("adminLeave", "approveLeave"):
            return _deny("approve or reject leave")
        blocked = _need_confirm()
        if blocked:
            return blocked
        status_value = (leave_status or "").strip().lower()
        if status_value not in ("approved", "rejected", "pending", "cancelled"):
            return _as_text(
                {
                    "success": False,
                    "message": (
                        "leave_status must be approved, rejected, pending, or cancelled. "
                        "Do not update status."
                    ),
                }
            )
        payload = {"leave_status": status_value}
        comment = (admin_comment or "").strip()
        if comment:
            payload["adminComment"] = comment
        try:
            return _as_text(
                _slim_leave_write_payload(client.update_leave_status(leave_id, payload))
            )
        except HrmsApiError as exc:
            return _error_text(exc)

    @tool
    def search_employees_for_leave(
        search: str = "",
        limit: int = 0,
    ) -> str:
        """List/search active employees for Admin Add Leave (includes the admin themselves).
        CRITICAL: when Admin Add Leave is the path and no person is named yet (including bare
        'apply leave' / 'apply full day leave' when apply_leave is not allowed, or
        'for another/other employee'), call with empty search FIRST and show the live list
        (name + user_code) — do not ask for name/code before listing.
        If they typed a name/code, pass that as search.
        Returns user_id (User Mongo _id) and employee_id — use user_id on admin_apply_leave
        and employee_id so shift clocks match that employee. Never invent ids.
        """
        if access_loaded and not _allowed("adminLeave", "createLeavePolicy"):
            return _deny("search employees for admin leave apply")
        q = str(search or "").strip()
        params: dict = {"status": "active"}
        if q:
            params["search"] = q
        default_lim = 100 if not q else 20
        lim = int(limit or 0) or default_lim
        params["limit"] = min(max(lim, 1), 100)
        params["page"] = 1
        try:
            payload = _slim_employees_for_leave_payload(client.list_employees(params))
            if isinstance(payload, dict) and not q:
                payload["next_step"] = (
                    "Show this employee list to the user and ask which employee. "
                    "Do not pick the first row. Do not ask for leave type/reason/date "
                    "until the user names one employee from this list."
                )
            return _as_text(payload)
        except HrmsApiError as exc:
            return _error_text(exc)

    @tool
    def admin_apply_leave(
        user_id_for_leave: str,
        leave_type_id: str,
        reason: str,
        start_date_time: str,
        end_date_time: str,
        leave_time_duration: str = "full_day",
        employee_id: str = "",
    ) -> str:
        """Apply leave via Admin Add Leave (HRMS + Add Leave employee dropdown).
        Use for another employee, OR for the logged-in admin when apply_leave is not allowed
        (admin may select themselves in the dropdown). Same fields as own apply_leave.
        NEVER use apply_leave for another person — that always creates under the session user.
        user_id_for_leave: User Mongo _id from search_employees_for_leave (not Employee id).
        employee_id: optional Employee Mongo _id from the same search row (for shift clocks).
        leave_type_id from get_leave_types. reason min length enforced. Do not rewrite reason.
        leave_time_duration: full_day, first_half, second_half, or hourly.
        For first/second/full day the tool sets clocks from THAT employee's shift when
        employee_id is provided. Hourly keeps the times you pass.
        Dates DD-MM-YYYY HH:mm must use a leave day the USER named
        (today/tomorrow or a calendar date). Never invent or default to today.
        Clock times alone are not a leave date. Requires confirmation (yes). Never invent user_id.
        """
        if access_loaded and not _allowed("adminLeave", "createLeavePolicy"):
            return _deny("apply leave for other employees")
        blocked = _need_confirm()
        if blocked:
            return blocked
        target_user = str(user_id_for_leave or "").strip()
        if not target_user:
            return _as_text(
                {
                    "success": False,
                    "message": (
                        "user_id_for_leave is required from "
                        "search_employees_for_leave. Do not invent an id."
                    ),
                }
            )
        # HRMS Admin Add Leave can select the logged-in admin themselves.
        # Prefer apply_leave only when employee self-apply flag is available.
        if (
            target_user == str(user_id or "").strip()
            and _allowed("employeeLeave", "createLeaveRequest")
        ):
            return _as_text(
                {
                    "success": False,
                    "message": (
                        "For the logged-in user's own leave use apply_leave when "
                        "that tool is allowed, not admin_apply_leave."
                    ),
                }
            )
        type_id = str(leave_type_id or "").strip()
        note = " ".join(str(reason or "").split())
        if not type_id:
            return _as_text(
                {
                    "success": False,
                    "message": (
                        "leave_type_id is required from get_leave_types. Do not invent."
                    ),
                }
            )
        if not note:
            return _as_text(
                {
                    "success": False,
                    "message": "Leave reason is missing. Ask only for the reason.",
                }
            )
        if len(note) < LEAVE_REASON_MIN:
            return _as_text(
                {
                    "success": False,
                    "message": (
                        f"Leave reason is too short ({len(note)} characters). "
                        f"It must be at least {LEAVE_REASON_MIN} characters."
                    ),
                }
            )
        if not _recent_user_stated_leave_date(session):
            return _missing_leave_date_payload()
        duration = str(leave_time_duration or "full_day").strip().lower()
        if duration not in ("full_day", "first_half", "second_half", "hourly"):
            return _as_text(
                {
                    "success": False,
                    "message": (
                        "leave_time_duration must be full_day, first_half, "
                        "second_half, or hourly."
                    ),
                }
            )
        eid = str(employee_id or "").strip()
        start_date_time, end_date_time, shift_error = _shift_window(
            start_date_time,
            end_date_time,
            duration,
            "apply",
            employee_id=eid,
        )
        if shift_error:
            return shift_error
        payload = {
            "user_id": target_user,
            "leave_type_id": type_id,
            "reason": note,
            "start_date_time": start_date_time,
            "end_date_time": end_date_time,
            "leaveTimeDuration": duration,
        }
        try:
            return _as_text(_slim_leave_write_payload(client.apply_leave(payload)))
        except HrmsApiError as exc:
            return _error_text(exc)

    @tool
    def bulk_delete_leave(leave_ids: str) -> str:
        """Bulk-delete leave records (HRMS Leave Delete All).
        leave_ids: comma-separated Mongo _id values (or JSON array) from the latest
        list_leave_requests / list_my_leaves for the filter the user asked
        (e.g. all pending, all rejected). Never invent ids. Never use row numbers.
        Admin with updateLeaveBalance may delete across employees; otherwise API
        limits to own pending. Call the list tool again first if ids may be stale.
        Requires confirmation (yes) naming the filter/count.
        Single row → prefer delete_leave.
        """
        if access_loaded and not can_any(
            access,
            [
                ("adminLeave", "deleteAllRecords"),
                ("employeeLeave", "deleteAllRecords"),
                ("adminLeave", "updateLeaveBalance"),
                ("employeeLeave", "updateOwnLeave"),
            ],
        ):
            return _deny("bulk-delete leave")
        blocked = _need_confirm()
        if blocked:
            return blocked
        ids = _parse_id_list(leave_ids)
        if not ids:
            return _as_text(
                {
                    "success": False,
                    "message": (
                        "leave_ids is required (comma-separated Mongo _ids "
                        "from the latest leave list)."
                    ),
                }
            )
        if len(ids) > 500:
            return _as_text(
                {
                    "success": False,
                    "message": "Too many ids in one request (max 500). Split the batch.",
                }
            )
        try:
            return _as_text(client.bulk_delete_leaves(ids))
        except HrmsApiError as exc:
            return _error_text(exc)

    tools = []
    if not access_loaded or can_any(
        access,
        [
            ("employeeLeave", "createLeaveRequest"),
            ("employeeLeave", "updateOwnLeave"),
            ("leaveType", "viewLeaveType"),
            ("leaveType", "addLeaveType"),
            ("leaveType", "updateLeaveType"),
            ("leaveType", "deleteLeaveType"),
            ("adminLeave", "viewLeaveRequests"),
            ("adminLeave", "createLeavePolicy"),
        ],
    ):
        tools.append(get_leave_types)
    if not access_loaded or can_access(access, "leaveType", "addLeaveType"):
        tools.append(create_leave_type)
    if not access_loaded or can_access(access, "leaveType", "updateLeaveType"):
        tools.append(update_leave_type)
    if not access_loaded or can_access(access, "leaveType", "deleteLeaveType"):
        tools.append(delete_leave_type)
    if not access_loaded or can_access(access, "employeeLeave", "viewOwnLeave"):
        tools.append(list_my_leaves)
    if not access_loaded or can_access(access, "employeeLeave", "createLeaveRequest"):
        tools.append(apply_leave)
    if not access_loaded or can_access(access, "adminLeave", "createLeavePolicy"):
        tools.extend([search_employees_for_leave, admin_apply_leave])
    if not access_loaded or can_access(access, "employeeLeave", "updateOwnLeave"):
        tools.append(update_leave)
    if not access_loaded or can_access(access, "employeeLeave", "cancelOwnLeave"):
        tools.append(cancel_leave)
    if not access_loaded or can_any(
        access,
        [
            ("employeeLeave", "updateOwnLeave"),
            ("adminLeave", "updateLeaveBalance"),
        ],
    ):
        tools.append(delete_leave)
    if not access_loaded or can_any(
        access,
        [
            ("adminLeave", "deleteAllRecords"),
            ("employeeLeave", "deleteAllRecords"),
            ("adminLeave", "updateLeaveBalance"),
            ("employeeLeave", "updateOwnLeave"),
        ],
    ):
        tools.append(bulk_delete_leave)
    if not access_loaded or can_access(access, "adminLeave", "viewLeaveRequests"):
        tools.append(list_leave_requests)
    if not access_loaded or can_access(access, "adminLeave", "approveLeave"):
        tools.append(update_leave_status)
    return tools