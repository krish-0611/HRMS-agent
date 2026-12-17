import json
import re
from calendar import monthrange
from datetime import date

from langchain_core.tools import tool

from core.permissions import can_access, can_any
from tools.leave_client import HrmsApiError
from tools.overtime_client import OvertimeClient

OVERTIME_REASON_MIN = 10
OVERTIME_REASON_MAX = 1000
OVERTIME_PROJECT_NAME_MIN = 2
OVERTIME_PROJECT_NAME_MAX = 120
_STATUSES = ("pending", "approved", "rejected")

_MONTH_NAME = {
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
_TIME_RANGE_SPLIT = re.compile(
    r"(?i)\s*(?:\bto\b|\buntil\b|-|–|—)\s*"
)
_AMPM_TIME = re.compile(
    r"(?i)^\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\s*$"
)
_HMS_TIME = re.compile(r"^\s*(\d{1,2}):(\d{2})(?::\d{2})?\s*$")
_ISO_DATE = re.compile(r"^\s*(\d{4})-(\d{1,2})-(\d{1,2})\s*$")
_DMY_DATE = re.compile(
    r"^\s*(\d{1,2})[/.\-](\d{1,2})(?:[/.\-](\d{2,4}))?\s*$"
)
_NAMED_DATE = re.compile(
    r"(?i)^\s*(\d{1,2})(?:st|nd|rd|th)?\s+"
    r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|"
    r"nov(?:ember)?|dec(?:ember)?)"
    r"(?:\s+(\d{2,4}))?\s*$"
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


def _slim_employee(value):
    if not isinstance(value, dict):
        return value
    row = {}
    if "_id" in value:
        row["_id"] = value["_id"]
    for key in ("firstName", "lastName"):
        if key in value:
            row[key] = value[key]
    user = value.get("userId")
    if isinstance(user, dict):
        slim_user = {}
        if user.get("_id"):
            slim_user["_id"] = user["_id"]
        if user.get("user_code"):
            slim_user["user_code"] = user["user_code"]
        if slim_user:
            row["userId"] = slim_user
    return row


def _slim_overtime(item):
    """Keep fields needed for list / update / approve / delete replies."""
    if not isinstance(item, dict):
        return item
    row = {}
    for key in (
        "_id",
        "date",
        "start_time",
        "end_time",
        "project_name",
        "reason",
        "overtime_status",
        "status_update_date",
    ):
        if key in item:
            row[key] = item[key]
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


def _slim_list_payload(payload):
    """Slim HRMS overtime list / detail envelopes for the model."""
    if not isinstance(payload, dict):
        return payload
    data = payload.get("data")
    if isinstance(data, list):
        return _slim_envelope(payload, [_slim_overtime(x) for x in data])
    if isinstance(data, dict):
        out = {}
        for key in ("page", "limit", "total", "totalPages", "counts"):
            if key in data:
                out[key] = data[key]
        items = data.get("items")
        if isinstance(items, list):
            out["items"] = [_slim_overtime(x) for x in items]
        elif not items and any(k in data for k in ("_id", "date", "overtime_status")):
            return _slim_envelope(payload, _slim_overtime(data))
        else:
            for key, value in data.items():
                if key not in out:
                    out[key] = value
        return _slim_envelope(payload, out)
    return {
        "success": payload.get("success"),
        "message": payload.get("message"),
        "data": data,
    }


def _user_id_from_employee(item: dict) -> str:
    """Admin create needs User Mongo _id (employee.userId._id)."""
    user = item.get("userId")
    if isinstance(user, dict) and user.get("_id"):
        return str(user["_id"])
    if user is not None and not isinstance(user, dict):
        return str(user)
    return ""


def _slim_employee_search(item):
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
        _slim_employee_search(x)
        for x in items
        if isinstance(x, dict) and _user_id_from_employee(x)
    ]
    return {
        "success": payload.get("success"),
        "message": payload.get("message"),
        "data": {"items": slim, "count": len(slim)},
    }


def _default_month_range() -> tuple[str, str]:
    today = date.today()
    start = today.replace(day=1)
    end = today.replace(day=monthrange(today.year, today.month)[1])
    return start.isoformat(), end.isoformat()


def _year_from_token(token: str | None, today: date) -> int | None:
    if token is None or str(token).strip() == "":
        return today.year
    text = str(token).strip()
    if not text.isdigit():
        return None
    year = int(text)
    if len(text) == 2:
        year += 2000
    if year < 2000 or year > 2100:
        return None
    return year


def _safe_iso_date(year: int, month: int, day: int) -> str | None:
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def _normalize_date(value: str, today: date | None = None) -> str | None:
    """Accept natural chat dates; return YYYY-MM-DD. Never invent a day/month."""
    text = " ".join(str(value or "").strip().split())
    if not text:
        return None
    ref = today or date.today()

    iso = _ISO_DATE.match(text)
    if iso:
        return _safe_iso_date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3)))

    dmy = _DMY_DATE.match(text)
    if dmy:
        day, month = int(dmy.group(1)), int(dmy.group(2))
        year = _year_from_token(dmy.group(3), ref)
        if year is None:
            return None
        return _safe_iso_date(year, month, day)

    named = _NAMED_DATE.match(text)
    if named:
        day = int(named.group(1))
        month = _MONTH_NAME.get(named.group(2).lower())
        year = _year_from_token(named.group(3), ref)
        if month is None or year is None:
            return None
        return _safe_iso_date(year, month, day)

    # Already ISO with optional time prefix
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return _safe_iso_date(int(text[0:4]), int(text[5:7]), int(text[8:10]))
    return None


def _normalize_time(value: str) -> str | None:
    """Accept HH:mm / 12 AM / 1:30 PM; return HH:mm 24-hour. No invent."""
    text = " ".join(str(value or "").strip().split())
    if not text:
        return None

    hms = _HMS_TIME.match(text)
    if hms and not re.search(r"(?i)\b(am|pm)\b", text):
        hour, minute = int(hms.group(1)), int(hms.group(2))
        if hour > 23 or minute > 59:
            return None
        return f"{hour:02d}:{minute:02d}"

    ampm = _AMPM_TIME.match(text)
    if not ampm:
        return None
    hour = int(ampm.group(1))
    minute = int(ampm.group(2) or 0)
    meridiem = (ampm.group(3) or "").lower()
    if minute > 59:
        return None
    if meridiem:
        if hour < 1 or hour > 12:
            return None
        if meridiem == "am":
            hour = 0 if hour == 12 else hour
        else:
            hour = 12 if hour == 12 else hour + 12
    elif hour > 23:
        return None
    return f"{hour:02d}:{minute:02d}"


def _split_time_range(text: str) -> tuple[str, str] | None:
    """If user wrote both clocks in one string (e.g. '12 AM to 1 PM'), split them."""
    raw = " ".join(str(text or "").strip().split())
    if not raw:
        return None
    parts = _TIME_RANGE_SPLIT.split(raw, maxsplit=1)
    if len(parts) != 2:
        return None
    left, right = parts[0].strip(), parts[1].strip()
    if not left or not right:
        return None
    start = _normalize_time(left)
    end = _normalize_time(right)
    if not start or not end:
        return None
    return start, end


def _resolve_times(start_time: str, end_time: str) -> tuple[str, str] | None:
    """Normalize start/end; also accept a combined range in start_time or end_time."""
    start_raw = str(start_time or "").strip()
    end_raw = str(end_time or "").strip()

    range_from_start = _split_time_range(start_raw)
    if range_from_start:
        return range_from_start

    range_from_end = _split_time_range(end_raw)
    if range_from_end and not start_raw:
        return range_from_end

    start = _normalize_time(start_raw) if start_raw else None
    end = _normalize_time(end_raw) if end_raw else None
    if start and end:
        return start, end
    return None


def _clean_date(value: str) -> str:
    return _normalize_date(value) or ""


def _clean_time(value: str) -> str:
    return _normalize_time(value) or ""


def _validate_create_fields(
    project_name: str,
    date_value: str,
    start_time: str,
    end_time: str,
    reason: str,
) -> tuple[str, str, str, str] | str:
    """Return (date, start, end, project) or an error message string."""
    project = " ".join(str(project_name or "").split())
    if len(project) < OVERTIME_PROJECT_NAME_MIN:
        return (
            f"project_name must be at least {OVERTIME_PROJECT_NAME_MIN} characters."
        )
    if len(project) > OVERTIME_PROJECT_NAME_MAX:
        return (
            f"project_name must be {OVERTIME_PROJECT_NAME_MAX} characters or less."
        )
    normalized_date = _normalize_date(date_value)
    if not normalized_date:
        return (
            "Could not understand the date. "
            "Use a real date like 28/11/2026 or 2026-11-28."
        )
    resolved = _resolve_times(start_time, end_time)
    if not resolved:
        return (
            "Could not understand start/end time. "
            "Examples: 12 AM to 1 PM, or 00:00 and 13:00."
        )
    start, end = resolved
    if start == end:
        return "start_time and end_time must be different."
    note = " ".join(str(reason or "").split())
    if note and len(note) < OVERTIME_REASON_MIN:
        return f"reason must be at least {OVERTIME_REASON_MIN} characters when provided."
    if len(note) > OVERTIME_REASON_MAX:
        return f"reason must be {OVERTIME_REASON_MAX} characters or less."
    return normalized_date, start, end, project


def build_overtime_tools(token: str, user_id: str, session: dict) -> list:
    """Overtime tools gated by session access when access_loaded is true."""
    client = OvertimeClient(token)
    access = session.get("access") or {}
    access_loaded = bool(session.get("access_loaded"))
    session_user_id = str(user_id or "").strip()

    def _allowed(module: str, permission: str) -> bool:
        if not access_loaded:
            return True
        return can_access(access, module, permission)

    def _can_any(checks: list[tuple[str, str]]) -> bool:
        if not access_loaded:
            return True
        return can_any(access, checks)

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

    def _list_params(
        start_date: str = "",
        end_date: str = "",
        status: str = "",
        search: str = "",
        page: int = 0,
        limit: int = 0,
        include_counts: bool = False,
    ) -> dict:
        params: dict = {}
        start = _clean_date(start_date)
        end = _clean_date(end_date)
        if not start and not end:
            start, end = _default_month_range()
        if start:
            params["start_date"] = start
        if end:
            params["end_date"] = end
        status_text = str(status or "").strip().lower()
        if status_text and status_text != "all":
            params["status"] = status_text
        if search and str(search).strip():
            params["search"] = str(search).strip()
        if page and int(page) > 0:
            params["page"] = int(page)
        if limit and int(limit) > 0:
            params["limit"] = int(limit)
        if include_counts:
            params["include_counts"] = "true"
        return params

    tools = []

    can_view_own = _can_any(
        [
            ("employeeOvertime", "viewOvertimeLogs"),
            ("adminOvertime", "viewOvertimeLogs"),
        ]
    )
    can_view_team = (not access_loaded) or _allowed(
        "adminOvertime", "viewOvertimeLogs"
    )
    can_submit = (not access_loaded) or _allowed(
        "employeeOvertime", "submitOvertime"
    ) or _allowed("adminOvertime", "approveOvertime")
    can_update = _can_any(
        [
            ("employeeOvertime", "updateOwnOvertime"),
            ("adminOvertime", "updateOvertimeRates"),
        ]
    )
    can_delete = _can_any(
        [
            ("employeeOvertime", "updateOwnOvertime"),
            ("adminOvertime", "deleteOvertime"),
        ]
    )
    can_approve = (not access_loaded) or _allowed(
        "adminOvertime", "approveOvertime"
    )
    can_analytics = (not access_loaded) or _allowed(
        "adminOvertime", "viewOvertimeAnalytics"
    )
    can_bulk_delete = _can_any(
        [
            ("adminOvertime", "deleteAllRecords"),
            ("employeeOvertime", "deleteAllRecords"),
            ("adminOvertime", "deleteOvertime"),
            ("employeeOvertime", "updateOwnOvertime"),
        ]
    )

    def _analytics_params(year: int = 0, month: int = 0) -> dict:
        params: dict = {}
        y = int(year or 0)
        if y < 2000 or y > 2100:
            y = date.today().year
        params["year"] = y
        m = int(month or 0)
        if 1 <= m <= 12:
            params["month"] = m
        return params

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

    if can_view_own:

        @tool
        def list_my_overtime(
            start_date: str = "",
            end_date: str = "",
            status: str = "",
            search: str = "",
        ) -> str:
            """List the logged-in user's OWN overtime records only.
            Use for: my overtime / my OT / show my overtime data.
            Also use when the user has no team list tool and asks for all / approved / pending /
            rejected overtime data (own status filter) — do not invent a team permission denial.
            When list_team_overtime is available, use that for team/org/another employee's OT instead.
            start_date / end_date: YYYY-MM-DD. If both empty, uses the current calendar month.
            status: pending | approved | rejected | all (optional). Pass approved when they ask approved.
            search: optional text filter (project/reason).
            Reply only from this tool result. Do not invent overtime rows.
            """
            if access_loaded and not can_view_own:
                return _deny("view overtime")
            if not session_user_id:
                return _as_text(
                    {
                        "success": False,
                        "message": "Logged-in user id is missing. Cannot list overtime.",
                    }
                )
            try:
                params = _list_params(
                    start_date=start_date,
                    end_date=end_date,
                    status=status,
                    search=search,
                )
                return _as_text(
                    _slim_list_payload(
                        client.list_by_user(session_user_id, params=params)
                    )
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.append(list_my_overtime)

    if can_view_team:

        @tool
        def list_team_overtime(
            start_date: str = "",
            end_date: str = "",
            status: str = "pending",
            search: str = "",
            page: int = 1,
            limit: int = 50,
        ) -> str:
            """List team/org overtime (admin). Includes counts when available.
            Use for: all overtime, all overtime requests, all apply overtime data, team/org OT,
            another employee's OT — never use list_my_overtime for these.
            start_date / end_date: YYYY-MM-DD. If both empty, uses the current calendar month.
            status: pending | approved | rejected | all.
            Pass status=all when the user wants all/every OT. Pass pending only for pending review.
            Default pending if status omitted (admin review). Prefer explicit status=all for 'all' asks.
            search: optional employee name / project / reason filter.
            Use before approve/reject/update/delete to get overtime _id.
            Reply only from this tool result. Do not invent overtime rows.
            """
            if access_loaded and not _allowed("adminOvertime", "viewOvertimeLogs"):
                return _deny("view team overtime")
            try:
                params = _list_params(
                    start_date=start_date,
                    end_date=end_date,
                    status=status,
                    search=search,
                    page=page,
                    limit=limit,
                    include_counts=True,
                )
                return _as_text(_slim_list_payload(client.list_all(params=params)))
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.append(list_team_overtime)

    if can_submit:

        @tool
        def submit_overtime(
            date: str,
            start_time: str,
            end_time: str = "",
            project_name: str = "",
            reason: str = "",
        ) -> str:
            """Submit overtime for the logged-in user (creates pending).
            date: natural OK (28/11, 28/11/2026, 2026-11-28) — tool normalizes to YYYY-MM-DD.
            start_time / end_time: natural OK (12 AM, 1 PM, 00:00). If both times are in
            one phrase (e.g. start_time='12 AM to 1 PM'), end_time may be empty.
            project_name: required (min 2 chars). reason: optional (min 10 if provided).
            Always uses the session user_id — never invent another user.
            Requires user confirmation (yes) before calling.
            """
            if access_loaded and not (
                _allowed("employeeOvertime", "submitOvertime")
                or _allowed("adminOvertime", "approveOvertime")
            ):
                return _deny("submit overtime")
            blocked = _need_confirm()
            if blocked:
                return blocked
            if not session_user_id:
                return _as_text(
                    {
                        "success": False,
                        "message": "Logged-in user id is missing. Cannot submit overtime.",
                    }
                )
            validated = _validate_create_fields(
                project_name, date, start_time, end_time, reason
            )
            if isinstance(validated, str):
                return _as_text({"success": False, "message": validated})
            norm_date, norm_start, norm_end, project = validated
            payload = {
                "user_id": session_user_id,
                "date": norm_date,
                "start_time": norm_start,
                "end_time": norm_end,
                "project_name": project,
                "reason": " ".join(str(reason or "").split()),
            }
            try:
                return _as_text(_slim_list_payload(client.create(payload)))
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.append(submit_overtime)

    if can_update:

        @tool
        def update_overtime(
            overtime_id: str,
            date: str = "",
            start_time: str = "",
            end_time: str = "",
            project_name: str = "",
            reason: str = "",
        ) -> str:
            """Update an overtime record by Mongo _id.
            Employees: own pending only (API-enforced). Admins with updateOvertimeRates: any.
            Pass only fields to change. Natural date/time OK (tool normalizes).
            Combined '12 AM to 1 PM' in start_time is OK when changing both clocks.
            overtime_id from the latest list_my_overtime / list_team_overtime.
            Requires user confirmation (yes) before calling.
            """
            if access_loaded and not can_update:
                return _deny("update overtime")
            blocked = _need_confirm()
            if blocked:
                return blocked
            oid = str(overtime_id or "").strip()
            if not oid:
                return _as_text(
                    {"success": False, "message": "overtime_id is required."}
                )
            payload: dict = {}
            if date and str(date).strip():
                norm_date = _normalize_date(date)
                if not norm_date:
                    return _as_text(
                        {
                            "success": False,
                            "message": (
                                "Could not understand the date. "
                                "Use a real date like 28/11/2026 or 2026-11-28."
                            ),
                        }
                    )
                payload["date"] = norm_date
            if (start_time and str(start_time).strip()) or (
                end_time and str(end_time).strip()
            ):
                resolved = _resolve_times(start_time, end_time)
                if not resolved:
                    # Single clock update (only start or only end)
                    if start_time and str(start_time).strip() and not (
                        end_time and str(end_time).strip()
                    ):
                        only_start = _normalize_time(start_time)
                        if not only_start:
                            return _as_text(
                                {
                                    "success": False,
                                    "message": (
                                        "Could not understand start_time. "
                                        "Examples: 12 AM, 00:00."
                                    ),
                                }
                            )
                        payload["start_time"] = only_start
                    elif end_time and str(end_time).strip() and not (
                        start_time and str(start_time).strip()
                    ):
                        only_end = _normalize_time(end_time)
                        if not only_end:
                            return _as_text(
                                {
                                    "success": False,
                                    "message": (
                                        "Could not understand end_time. "
                                        "Examples: 1 PM, 13:00."
                                    ),
                                }
                            )
                        payload["end_time"] = only_end
                    else:
                        return _as_text(
                            {
                                "success": False,
                                "message": (
                                    "Could not understand start/end time. "
                                    "Examples: 12 AM to 1 PM, or 00:00 and 13:00."
                                ),
                            }
                        )
                else:
                    payload["start_time"], payload["end_time"] = resolved
            if project_name and str(project_name).strip():
                project = " ".join(str(project_name).split())
                if len(project) < OVERTIME_PROJECT_NAME_MIN:
                    return _as_text(
                        {
                            "success": False,
                            "message": (
                                f"project_name must be at least "
                                f"{OVERTIME_PROJECT_NAME_MIN} characters."
                            ),
                        }
                    )
                payload["project_name"] = project
            if reason is not None and str(reason).strip() != "":
                note = " ".join(str(reason).split())
                if len(note) < OVERTIME_REASON_MIN:
                    return _as_text(
                        {
                            "success": False,
                            "message": (
                                f"reason must be at least "
                                f"{OVERTIME_REASON_MIN} characters when provided."
                            ),
                        }
                    )
                payload["reason"] = note
            if not payload:
                return _as_text(
                    {
                        "success": False,
                        "message": "Provide at least one field to update.",
                    }
                )
            try:
                return _as_text(_slim_list_payload(client.update(oid, payload)))
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.append(update_overtime)

    if can_delete:

        @tool
        def delete_overtime(overtime_id: str) -> str:
            """Soft-delete an overtime record by Mongo _id.
            Employees: own pending only. Admins with deleteOvertime: any.
            overtime_id from the latest list_my_overtime / list_team_overtime.
            Requires user confirmation (yes) before calling.
            """
            if access_loaded and not can_delete:
                return _deny("delete overtime")
            blocked = _need_confirm()
            if blocked:
                return blocked
            oid = str(overtime_id or "").strip()
            if not oid:
                return _as_text(
                    {"success": False, "message": "overtime_id is required."}
                )
            try:
                return _as_text(client.delete(oid))
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.append(delete_overtime)

    if can_approve:

        @tool
        def update_overtime_status(
            overtime_id: str,
            overtime_status: str,
            start_time: str = "",
            end_time: str = "",
        ) -> str:
            """Approve or reject an overtime request (admin).
            overtime_id from the latest list_team_overtime.
            overtime_status: approved | rejected (or pending to reopen).
            Optional start_time / end_time (natural or HH:mm) if adjusting clocks on approve.
            Requires user confirmation (yes) before calling.
            """
            if access_loaded and not _allowed("adminOvertime", "approveOvertime"):
                return _deny("approve or reject overtime")
            blocked = _need_confirm()
            if blocked:
                return blocked
            oid = str(overtime_id or "").strip()
            status = str(overtime_status or "").strip().lower()
            if not oid:
                return _as_text(
                    {"success": False, "message": "overtime_id is required."}
                )
            if status not in _STATUSES:
                return _as_text(
                    {
                        "success": False,
                        "message": "overtime_status must be pending, approved, or rejected.",
                    }
                )
            payload: dict = {"overtime_status": status}
            if (start_time and str(start_time).strip()) or (
                end_time and str(end_time).strip()
            ):
                resolved = _resolve_times(start_time, end_time)
                if resolved:
                    payload["start_time"], payload["end_time"] = resolved
                else:
                    if start_time and str(start_time).strip():
                        only_start = _normalize_time(start_time)
                        if not only_start:
                            return _as_text(
                                {
                                    "success": False,
                                    "message": "Could not understand start_time.",
                                }
                            )
                        payload["start_time"] = only_start
                    if end_time and str(end_time).strip():
                        only_end = _normalize_time(end_time)
                        if not only_end:
                            return _as_text(
                                {
                                    "success": False,
                                    "message": "Could not understand end_time.",
                                }
                            )
                        payload["end_time"] = only_end
            try:
                return _as_text(
                    _slim_list_payload(client.update_status(oid, payload))
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def search_employees_for_overtime(search: str = "", limit: int = 0) -> str:
            """List/search employees to create admin-approved overtime for them.
            CRITICAL: when creating OT for another/other employee and no person is named
            yet, call with empty search FIRST and show the live list (name + code) —
            do not ask for name/code before listing. If they typed a name/code, pass that
            as search. Returns user_id (User Mongo _id) — pass that as user_id on
            admin_create_approved_overtime. Never invent a user_id. Never pick the first
            row yourself. If multiple matches, list them and ask which one.
            """
            if access_loaded and not _allowed("adminOvertime", "approveOvertime"):
                return _deny("search employees for overtime")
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
            if isinstance(payload, dict):
                items = []
                data = payload.get("data")
                if isinstance(data, dict) and isinstance(data.get("items"), list):
                    items = data["items"]
                if not q:
                    payload["next_step"] = (
                        "Show this employee list to the user and ask which employee "
                        "to create approved overtime for. Do not pick the first row. "
                        "Do not ask date/time/project/reason until they name one "
                        "employee from this list. Then collect OT fields and on yes "
                        "call admin_create_approved_overtime with that row's user_id."
                    )
                elif len(items) == 1:
                    row = items[0] if isinstance(items[0], dict) else {}
                    payload["next_step"] = (
                        f"Employee resolved: {row.get('name') or 'selected'}. "
                        "Use this row's user_id on admin_create_approved_overtime. "
                        "Ask only missing OT fields (date → start/end → project → "
                        "optional reason). Do not invent a user_id."
                    )
                elif len(items) > 1:
                    payload["next_step"] = (
                        "Multiple employees matched. List them and ask which one. "
                        "Do not pick the first row. Do not invent a user_id."
                    )
            return _as_text(payload)

        @tool
        def admin_create_approved_overtime(
            user_id: str,
            date: str,
            start_time: str,
            end_time: str = "",
            project_name: str = "",
            reason: str = "",
        ) -> str:
            """Create an already-approved overtime for an employee (admin).
            user_id: User Mongo _id from search_employees_for_overtime (not Employee id).
            Natural date/time OK (tool normalizes). Combined '12 AM to 1 PM' in start_time OK.
            project_name required.
            Requires user confirmation (yes) before calling.
            """
            if access_loaded and not _allowed("adminOvertime", "approveOvertime"):
                return _deny("create approved overtime")
            blocked = _need_confirm()
            if blocked:
                return blocked
            target_user = str(user_id or "").strip()
            if not target_user:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "user_id is required from search_employees_for_overtime."
                        ),
                    }
                )
            validated = _validate_create_fields(
                project_name, date, start_time, end_time, reason
            )
            if isinstance(validated, str):
                return _as_text({"success": False, "message": validated})
            norm_date, norm_start, norm_end, project = validated
            payload = {
                "user_id": target_user,
                "date": norm_date,
                "start_time": norm_start,
                "end_time": norm_end,
                "project_name": project,
                "reason": " ".join(str(reason or "").split()),
            }
            try:
                return _as_text(
                    _slim_list_payload(client.create_admin_approved(payload))
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.extend(
            [
                update_overtime_status,
                search_employees_for_overtime,
                admin_create_approved_overtime,
            ]
        )

    if can_analytics:

        @tool
        def get_overtime_analytics_dashboard(year: int = 0, month: int = 0) -> str:
            """Overtime analytics dashboard KPIs (admin).
            year: e.g. 2026; if 0/omitted use today's year.
            month: optional 1-12 for a single month; omit for full year.
            Returns totalHours, employeesWithOvertime, avgHoursPerEmployee,
            topDepartment, pendingRequests from the live API.
            Reply only from this tool. Never invent KPIs or pay amounts.
            """
            if access_loaded and not _allowed(
                "adminOvertime", "viewOvertimeAnalytics"
            ):
                return _deny("view overtime analytics")
            try:
                return _as_text(
                    client.analytics_dashboard(_analytics_params(year, month))
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def get_overtime_hours_by_month(year: int = 0) -> str:
            """Overtime approved hours by month for a year (admin analytics).
            year: e.g. 2026; if 0/omitted use today's year.
            Reply only from this tool series. Never invent hours.
            """
            if access_loaded and not _allowed(
                "adminOvertime", "viewOvertimeAnalytics"
            ):
                return _deny("view overtime analytics")
            try:
                return _as_text(
                    client.analytics_hours_by_month(_analytics_params(year, 0))
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def get_overtime_hours_by_department(year: int = 0, month: int = 0) -> str:
            """Overtime approved hours by department (admin analytics).
            year: e.g. 2026; if 0/omitted use today's year.
            month: optional 1-12; omit for full year.
            Reply only from this tool series. Never invent hours.
            """
            if access_loaded and not _allowed(
                "adminOvertime", "viewOvertimeAnalytics"
            ):
                return _deny("view overtime analytics")
            try:
                return _as_text(
                    client.analytics_hours_by_department(
                        _analytics_params(year, month)
                    )
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def get_overtime_top_employees(year: int = 0, month: int = 0) -> str:
            """Top employees by approved overtime hours (admin analytics).
            year: e.g. 2026; if 0/omitted use today's year.
            month: optional 1-12; omit for full year.
            Reply only from this tool series. Never invent names or hours.
            """
            if access_loaded and not _allowed(
                "adminOvertime", "viewOvertimeAnalytics"
            ):
                return _deny("view overtime analytics")
            try:
                return _as_text(
                    client.analytics_top_employees(_analytics_params(year, month))
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.extend(
            [
                get_overtime_analytics_dashboard,
                get_overtime_hours_by_month,
                get_overtime_hours_by_department,
                get_overtime_top_employees,
            ]
        )

    if can_bulk_delete:

        @tool
        def bulk_delete_overtime(overtime_ids: str) -> str:
            """Soft-delete multiple overtime records at once.
            overtime_ids: comma-separated Mongo _id values from the latest
            list_my_overtime / list_team_overtime (or a JSON array of ids).
            Never invent ids. Never use row numbers.
            Admins with deleteOvertime may delete any; others only own pending (API).
            Requires user confirmation (yes) before calling.
            For a single id prefer delete_overtime; use this for several / delete all selected.
            """
            if access_loaded and not can_bulk_delete:
                return _deny("bulk delete overtime")
            blocked = _need_confirm()
            if blocked:
                return blocked
            ids = _parse_id_list(overtime_ids)
            if not ids:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "overtime_ids is required (comma-separated Mongo _ids "
                            "from the latest overtime list)."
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
                return _as_text(client.bulk_delete(ids))
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.append(bulk_delete_overtime)

    return tools
