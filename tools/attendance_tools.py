import json
import os
import re
from calendar import monthrange
from datetime import date, datetime, timedelta, timezone

from langchain_core.tools import tool

from core.permissions import can_access, can_any
from tools.attendance_client import AttendanceClient
from tools.leave_client import HrmsApiError

_CLOCK_TYPES = ("work", "break", "clockout")
_REQUEST_TYPES = ("Missed Check-in", "Late Arrival", "Missed Check-out")
_REQUEST_STATUSES = ("pending", "approved", "rejected")

_ISO_DATE = re.compile(r"^\s*(\d{4})-(\d{1,2})-(\d{1,2})\s*$")
_DMY_DATE = re.compile(
    r"^\s*(\d{1,2})[/.\-](\d{1,2})(?:[/.\-](\d{2,4}))?\s*$"
)
_HMS_TIME = re.compile(r"^\s*(\d{1,2}):(\d{2})(?::\d{2})?\s*$")
_AMPM_TIME = re.compile(
    r"(?i)^\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\s*$"
)
_LOCAL_DISPLAY_DT = re.compile(
    r"^\s*(\d{1,2})-(\d{1,2})-(\d{4})\s+(\d{1,2}):(\d{2})\s*$"
)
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
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return _safe_iso_date(int(text[0:4]), int(text[5:7]), int(text[8:10]))
    return None


def _default_month_range() -> tuple[str, str]:
    today = date.today()
    start = today.replace(day=1)
    end = today.replace(day=monthrange(today.year, today.month)[1])
    return start.isoformat(), end.isoformat()


def _default_admin_report_date_range() -> tuple[str, str]:
    """Same default window as HRMS Attendance Approvals UI: prev month start → this month end."""
    today = date.today()
    if today.month == 1:
        start = date(today.year - 1, 12, 1)
    else:
        start = date(today.year, today.month - 1, 1)
    end = today.replace(day=monthrange(today.year, today.month)[1])
    return start.isoformat(), end.isoformat()


def _attendance_display_tz() -> timezone:
    """Same default as UPFR-HRMS-BE ATTENDANCE_TIMEZONE_OFFSET (+05:30). Env-overridable."""
    raw = str(os.environ.get("ATTENDANCE_TIMEZONE_OFFSET") or "+05:30").strip()
    match = re.match(r"^([+-])(\d{1,2}):?(\d{2})$", raw)
    if not match:
        return timezone(timedelta(hours=5, minutes=30))
    sign = 1 if match.group(1) == "+" else -1
    hours = int(match.group(2))
    minutes = int(match.group(3))
    return timezone(sign * timedelta(hours=hours, minutes=minutes))


def _to_local_display(value) -> str | None:
    """Convert API ISO timestamps to local wall-clock for replies. No invent."""
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        text = str(value).strip()
        if not text:
            return None
        # Already a plain HH:mm / HH:mm:ss shift clock — keep as-is.
        if re.fullmatch(r"\d{1,2}:\d{2}(?::\d{2})?", text):
            return text[:5] if len(text) >= 5 else text
        try:
            if text.endswith("Z"):
                text = text[:-1] + "+00:00"
            dt = datetime.fromisoformat(text)
        except ValueError:
            return text
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    local = dt.astimezone(_attendance_display_tz())
    return local.strftime("%d-%m-%Y %H:%M")


def _slim_entry(item):
    if not isinstance(item, dict):
        return item
    row = {}
    for key in ("type", "status"):
        if key in item:
            row[key] = item[key]
    for key in ("startAt", "finishAt"):
        if key in item and item[key] is not None:
            local = _to_local_display(item[key])
            row[key] = local if local else item[key]
    return row


def _slim_attendance(item):
    if not isinstance(item, dict):
        return item
    row = {}
    for key in (
        "_id",
        "date",
        "shiftDate",
        "status",
        "attendanceStatus",
        "totalWorkDuration",
        "totalBreakDuration",
        "lateArrival",
        "lateArrivalReason",
        "earlyLeaveRequested",
        "earlyLeaveReason",
        "forgotToClockOut",
    ):
        if key in item:
            row[key] = item[key]
    if "forgotToClockOutAt" in item and item["forgotToClockOutAt"] is not None:
        local = _to_local_display(item["forgotToClockOutAt"])
        row["forgotToClockOutAt"] = local if local else item["forgotToClockOutAt"]
    entries = item.get("entries")
    if isinstance(entries, list):
        row["entries"] = [_slim_entry(x) for x in entries if isinstance(x, dict)]
    shift = item.get("shiftId")
    if isinstance(shift, dict):
        slim_shift = {}
        for key in ("_id", "name", "code", "startTime", "endTime"):
            if key in shift:
                slim_shift[key] = shift[key]
        if slim_shift:
            row["shiftId"] = slim_shift
    return row


def _slim_envelope(payload, data):
    if not isinstance(payload, dict):
        return payload
    return {
        "success": payload.get("success"),
        "message": payload.get("message"),
        "data": data,
    }


def _slim_today_payload(payload):
    if not isinstance(payload, dict):
        return payload
    data = payload.get("data")
    if not isinstance(data, dict):
        return payload
    out = {}
    att = data.get("attendance")
    if isinstance(att, dict):
        out["attendance"] = _slim_attendance(att)
    elif att is not None:
        out["attendance"] = att
    for key in (
        "requiresLateReason",
        "requiresEarlyLeaveReason",
        "earlyLeaveDueToDepartureOnly",
        "effectiveRequiredWorkMinutes",
    ):
        if key in data:
            out[key] = data[key]
    for key in ("arrivalThresholdAt", "expectedDepartureAt"):
        if key in data and data[key] is not None:
            local = _to_local_display(data[key])
            out[key] = local if local else data[key]
    shift = data.get("employeeShift")
    if isinstance(shift, dict):
        slim_shift = {}
        for key in (
            "_id",
            "name",
            "code",
            "startTime",
            "endTime",
            "lateArrivalGraceMinutes",
            "requiredWorkMinutes",
            "crossesMidnight",
        ):
            if key in shift:
                slim_shift[key] = shift[key]
        if slim_shift:
            out["employeeShift"] = slim_shift
    return _slim_envelope(payload, out)


def _slim_team_employee(item):
    """Team/all-users employee row: local-display nested attendance (same as own slim)."""
    if not isinstance(item, dict):
        return item
    if isinstance(item.get("attendance"), list) or (
        "firstName" in item or "lastName" in item
    ):
        row: dict = {}
        for key in (
            "_id",
            "firstName",
            "lastName",
            "user_code",
            "employeeIdLogical",
            "department",
            "isActive",
        ):
            if key in item and item[key] is not None:
                row[key] = item[key]
        name = f"{item.get('firstName') or ''} {item.get('lastName') or ''}".strip()
        if name:
            row["employeeName"] = name
        uid = item.get("userId")
        if isinstance(uid, dict):
            slim_uid = {}
            for key in ("_id", "email", "user_code"):
                if key in uid and uid[key] is not None:
                    slim_uid[key] = uid[key]
            if slim_uid:
                row["userId"] = slim_uid
        elif uid is not None:
            row["userId"] = uid
        atts = item.get("attendance")
        if isinstance(atts, list):
            row["attendance"] = [
                _slim_attendance(a) for a in atts if isinstance(a, dict)
            ]
        analytics = item.get("analytics")
        if isinstance(analytics, dict):
            summary = analytics.get("rangeSummary")
            if isinstance(summary, dict):
                row["rangeSummary"] = dict(summary)
        return row
    if "entries" in item or "date" in item or "shiftDate" in item:
        return _slim_attendance(item)
    return item


def _slim_list_payload(payload):
    if not isinstance(payload, dict):
        return payload
    data = payload.get("data")
    if isinstance(data, list):
        return _slim_envelope(
            payload, [_slim_team_employee(x) for x in data]
        )
    if isinstance(data, dict):
        out = {}
        for key in ("page", "limit", "total", "totalPages", "holidays", "leaves", "calendar"):
            if key in data:
                out[key] = data[key]
        items = data.get("attendance") or data.get("items") or data.get("employees")
        if isinstance(items, list):
            out["items"] = [
                _slim_team_employee(x) if isinstance(x, dict) else x for x in items
            ]
        elif isinstance(data.get("attendance"), dict):
            out["attendance"] = _slim_attendance(data["attendance"])
        else:
            for key, value in data.items():
                if key not in out and key not in ("attendance", "items", "employees"):
                    out[key] = value
        return _slim_envelope(payload, out)
    return {
        "success": payload.get("success"),
        "message": payload.get("message"),
        "data": data,
    }


def _format_work_hm(minutes) -> str:
    """Same HH:mm style as HRMS formatWorkDurationHm. No invent."""
    try:
        raw = int(round(float(minutes)))
    except (TypeError, ValueError):
        raw = 0
    abs_m = abs(raw)
    return f"{abs_m // 60:02d}:{abs_m % 60:02d}"


def _format_work_delta_hm(previous_minutes, requested_minutes) -> str:
    """Same signed HH:mm style as HRMS formatWorkDurationDeltaHm."""
    try:
        prev = float(previous_minutes or 0)
    except (TypeError, ValueError):
        prev = 0.0
    try:
        nxt = float(requested_minutes or 0)
    except (TypeError, ValueError):
        nxt = 0.0
    diff = int(round(nxt - prev))
    if diff == 0:
        return "00:00"
    sign = "+" if diff > 0 else "-"
    return f"{sign} {_format_work_hm(abs(diff))}"


def _display_day_label(value) -> str | None:
    """Local calendar day DD-MM-YYYY from API date/ISO. No invent."""
    if value is None:
        return None
    local = _to_local_display(value)
    if local and " " in local:
        return local.split(" ", 1)[0]
    if isinstance(value, str):
        day = _normalize_date(value, date.today())
        if day:
            y, m, d = day.split("-")
            return f"{d}-{m}-{y}"
    return local


def _shift_label(value) -> str | None:
    """Live shift label from API string/object. No invent."""
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        return text or None
    if isinstance(value, dict):
        for key in ("name", "label", "shift", "code"):
            text = str(value.get(key) or "").strip()
            if text:
                return text
    text = str(value).strip()
    return text or None


def _slim_report_request(item):
    if not isinstance(item, dict):
        return item
    row = {}
    for key in (
        "_id",
        "attendanceDate",
        "submittedDate",
        "reason",
        "status",
        "reviewerNote",
        "reviewedAt",
        "employeeName",
        "employeeUserCode",
        "previousWorkMinutes",
        "requestedWorkMinutes",
        "workMinutesDelta",
    ):
        if key in item:
            row[key] = item[key]
    # Do not pass shift into tool JSON — Approvals UI has no Shift column; BE often
    # defaults "Day Shift" and the model would echo it.
    entries = item.get("requestedEntries")
    if isinstance(entries, list):
        row["requestedEntries"] = [_slim_entry(x) for x in entries if isinstance(x, dict)]
    # Prefer timeline alias used by admin list when requestedEntries absent on list rows.
    timeline = item.get("requestedTimelineEntries")
    if "requestedEntries" not in row and isinstance(timeline, list):
        row["requestedEntries"] = [
            _slim_entry(x) for x in timeline if isinstance(x, dict)
        ]
    # Approvals UI has no Request Type column. BE often defaults "Missed Check-in"
    # even for Work/Break entry-edit — omit that noise when entries exist.
    # Typed regularization (no clocks) may still surface requestType.
    has_entries = bool(row.get("requestedEntries"))
    if (not has_entries) and item.get("requestType"):
        row["requestType"] = item["requestType"]
    for key in ("employeeId", "userId", "reviewedByUserId"):
        value = item.get(key)
        if isinstance(value, dict):
            slim = {}
            if value.get("_id"):
                slim["_id"] = value["_id"]
            for name_key in ("firstName", "lastName", "email", "user_code"):
                if value.get(name_key):
                    slim[name_key] = value[name_key]
            nested_user = value.get("userId")
            if isinstance(nested_user, dict):
                for name_key in ("user_code", "email"):
                    if nested_user.get(name_key) and name_key not in slim:
                        slim[name_key] = nested_user[name_key]
            if slim:
                row[key] = slim
        elif value is not None:
            row[key] = value
    if not row.get("employeeName"):
        emp = row.get("employeeId")
        if isinstance(emp, dict):
            name = (
                f"{str(emp.get('firstName') or '').strip()} "
                f"{str(emp.get('lastName') or '').strip()}"
            ).strip()
            if name:
                row["employeeName"] = name

    # HRMS Approvals table display fields (copy-only; values from live API minutes/dates).
    applied = _display_day_label(item.get("submittedDate") or item.get("createdAt"))
    if applied:
        row["appliedOn"] = applied
    att_day = _display_day_label(item.get("attendanceDate"))
    if att_day:
        row["date"] = att_day
    if "previousWorkMinutes" in item or "requestedWorkMinutes" in item:
        prev = item.get("previousWorkMinutes")
        req = item.get("requestedWorkMinutes")
        row["workingHoursBefore"] = _format_work_hm(prev)
        row["workingHoursAfter"] = _format_work_hm(req)
        if "workMinutesDelta" in item and item.get("workMinutesDelta") is not None:
            try:
                delta = int(round(float(item.get("workMinutesDelta"))))
                row["timeDifference"] = (
                    "00:00"
                    if delta == 0
                    else f"{'+' if delta > 0 else '-'} {_format_work_hm(abs(delta))}"
                )
            except (TypeError, ValueError):
                row["timeDifference"] = _format_work_delta_hm(prev, req)
        else:
            row["timeDifference"] = _format_work_delta_hm(prev, req)
    return row


def _slim_report_list_payload(payload):
    if not isinstance(payload, dict):
        return payload
    data = payload.get("data")
    if isinstance(data, list):
        return _slim_envelope(payload, [_slim_report_request(x) for x in data])
    if isinstance(data, dict):
        out = {}
        for key in ("page", "limit", "total", "totalPages", "counts", "summary"):
            if key in data:
                out[key] = data[key]
        items = data.get("items") or data.get("requests")
        if isinstance(items, list):
            out["items"] = [_slim_report_request(x) for x in items]
        elif any(k in data for k in ("_id", "requestType", "status")):
            return _slim_envelope(payload, _slim_report_request(data))
        return _slim_envelope(payload, out)
    return {
        "success": payload.get("success"),
        "message": payload.get("message"),
        "data": data,
    }


def _admin_detail_request(detail) -> dict:
    if not isinstance(detail, dict):
        return {}
    data = detail.get("data") if isinstance(detail.get("data"), dict) else detail
    if not isinstance(data, dict):
        return {}
    req = data.get("request")
    if isinstance(req, dict):
        return req
    return data


def _approve_entries_from_admin_detail(detail) -> tuple[list[dict], object | None]:
    """Pull live requested timeline entries for approve (same source as HRMS UI)."""
    req = _admin_detail_request(detail)
    raw_entries = (
        req.get("requestedTimelineEntries")
        or req.get("effectiveRequestedTimelineEntries")
        or req.get("requestedEntries")
        or []
    )
    entries: list[dict] = []
    if isinstance(raw_entries, list):
        for item in raw_entries:
            if not isinstance(item, dict):
                continue
            type_raw = str(item.get("type") or "").strip().casefold()
            if type_raw not in ("work", "break"):
                continue
            start_at = item.get("startAt")
            if not start_at:
                continue
            finish_at = item.get("finishAt")
            entries.append(
                {
                    "type": type_raw,
                    "startAt": start_at,
                    "finishAt": finish_at if finish_at is not None else None,
                }
            )
    return entries, req.get("attendanceDate") if req else None


def _enrich_from_admin_detail(detail) -> dict:
    """Copy live Approvals display fields from admin detail (no invent)."""
    req = _admin_detail_request(detail)
    if not req:
        return {}
    enrich: dict = {}
    for key in (
        "employeeName",
        "employeeUserCode",
        "attendanceDate",
        "submittedDate",
        "reason",
        "requestType",
        "status",
    ):
        if req.get(key) is not None:
            enrich[key] = req.get(key)
    # Omit shift — Approvals UI does not show it (BE default Day Shift noise).
    prev = req.get("currentWorkMinutes")
    if prev is None:
        prev = req.get("previousWorkMinutes")
    req_mins = req.get("effectiveRequestedWorkMinutes")
    if req_mins is None:
        req_mins = req.get("requestedWorkMinutes")
    if prev is not None:
        enrich["previousWorkMinutes"] = prev
    if req_mins is not None:
        enrich["requestedWorkMinutes"] = req_mins
    if req.get("workMinutesDelta") is not None:
        enrich["workMinutesDelta"] = req.get("workMinutesDelta")
    elif prev is not None and req_mins is not None:
        try:
            enrich["workMinutesDelta"] = int(round(float(req_mins) - float(prev)))
        except (TypeError, ValueError):
            pass
    return enrich


def _match_request_type(value: str) -> str | None:
    text = " ".join(str(value or "").strip().split())
    if not text:
        return None
    lowered = text.casefold()
    for label in _REQUEST_TYPES:
        if label.casefold() == lowered:
            return label
    aliases = {
        "missed check in": "Missed Check-in",
        "missed checkin": "Missed Check-in",
        "missed clock in": "Missed Check-in",
        "late": "Late Arrival",
        "late arrival": "Late Arrival",
        "missed check out": "Missed Check-out",
        "missed checkout": "Missed Check-out",
        "missed clock out": "Missed Check-out",
    }
    return aliases.get(lowered)


def _normalize_clock(value: str) -> str | None:
    """Accept HH:mm / 9 AM / 1:30 PM; return HH:mm 24-hour. No invent."""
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


def _to_utc_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _day_start_iso(day: str) -> str:
    year, month, day_n = (int(x) for x in day.split("-"))
    local = datetime(year, month, day_n, 0, 0, 0, tzinfo=_attendance_display_tz())
    return _to_utc_iso(local)


def _parse_entry_moment(day: str, value, last_dt: datetime | None) -> datetime | None:
    """Map wall-clock / ISO / local-display times onto attendance day. No invent."""
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=_attendance_display_tz())
        return dt.astimezone(_attendance_display_tz())

    text = str(value).strip()
    if not text:
        return None
    lowered = text.casefold()
    if lowered in ("null", "none", "active", "active session", "open"):
        return None

    local_disp = _LOCAL_DISPLAY_DT.match(text)
    if local_disp:
        d_day, d_month, d_year = (
            int(local_disp.group(1)),
            int(local_disp.group(2)),
            int(local_disp.group(3)),
        )
        hour, minute = int(local_disp.group(4)), int(local_disp.group(5))
        try:
            return datetime(
                d_year, d_month, d_day, hour, minute, 0, tzinfo=_attendance_display_tz()
            )
        except ValueError:
            return None

    clock = _normalize_clock(text)
    if clock:
        hour, minute = (int(x) for x in clock.split(":"))
        year, month, day_n = (int(x) for x in day.split("-"))
        local = datetime(
            year, month, day_n, hour, minute, 0, tzinfo=_attendance_display_tz()
        )
        while last_dt is not None and local < last_dt:
            local = local + timedelta(days=1)
        return local

    try:
        iso_text = text[:-1] + "+00:00" if text.endswith("Z") else text
        dt = datetime.fromisoformat(iso_text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_attendance_display_tz())
    return dt.astimezone(_attendance_display_tz())


def _parse_requested_entries(raw, attendance_day: str) -> tuple[list | None, str | None]:
    """Build BE requestedEntries from JSON/list. Returns (entries, error)."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None, "requested_entries is required for attendance edit requests."
    data = raw
    if isinstance(raw, str):
        text = raw.strip()
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return None, (
                "requested_entries must be a JSON array of "
                '{type, start/startAt, end/finishAt} objects.'
            )
    if not isinstance(data, list) or not data:
        return None, "requested_entries must be a non-empty JSON array."

    entries: list[dict] = []
    last_dt: datetime | None = None
    for index, item in enumerate(data):
        if not isinstance(item, dict):
            return None, f"Entry {index + 1} must be an object."
        type_raw = str(item.get("type") or "").strip().casefold()
        if type_raw not in ("work", "break"):
            return None, (
                f"Entry {index + 1} type must be work or break. "
                "Do not invent another type."
            )
        start_raw = item.get("startAt", item.get("start"))
        finish_raw = item.get(
            "finishAt", item.get("endAt", item.get("end", item.get("finish")))
        )
        start_dt = _parse_entry_moment(attendance_day, start_raw, last_dt)
        if start_dt is None:
            return None, (
                f"Entry {index + 1} needs a valid start time "
                "(e.g. 9:00 AM or 09:00). Do not invent times."
            )
        finish_missing = (
            finish_raw is None
            or str(finish_raw).strip() == ""
            or str(finish_raw).strip().casefold()
            in ("null", "none", "active", "active session", "open")
        )
        if finish_missing:
            entries.append(
                {
                    "type": type_raw,
                    "startAt": _to_utc_iso(start_dt),
                    "finishAt": None,
                }
            )
            last_dt = start_dt
            continue

        finish_dt = _parse_entry_moment(attendance_day, finish_raw, start_dt)
        if finish_dt is None:
            return None, (
                f"Entry {index + 1} needs a valid end time, or null for an active session."
            )
        if finish_dt < start_dt:
            finish_dt = finish_dt + timedelta(days=1)
        if finish_dt <= start_dt:
            return None, (
                f"Entry {index + 1} must be at least 1 minute "
                "(end after start)."
            )
        if (finish_dt - start_dt).total_seconds() < 60:
            return None, f"Entry {index + 1} must be at least 1 minute."
        entries.append(
            {
                "type": type_raw,
                "startAt": _to_utc_iso(start_dt),
                "finishAt": _to_utc_iso(finish_dt),
            }
        )
        last_dt = finish_dt
    return entries, None


def _parse_admin_entries(raw, attendance_day: str) -> tuple[list | None, str | None]:
    """Admin PUT entries — finishAt required on every row (BE Joi)."""
    entries, err = _parse_requested_entries(raw, attendance_day)
    if err:
        return None, err.replace("requested_entries", "entries")
    assert entries is not None
    for index, item in enumerate(entries):
        if item.get("finishAt") is None:
            return None, (
                f"Entry {index + 1} needs an end time for admin direct edit "
                "(open/active sessions are not allowed on admin PUT). "
                "Do not invent times."
            )
    return entries, None


def _employee_mongo_id(item: dict) -> str:
    """Employee document _id (not User id) for admin Add Attendance."""
    eid = item.get("_id")
    if eid is not None and not isinstance(eid, dict):
        return str(eid).strip()
    return ""


def _employee_has_linked_user(item: dict) -> bool:
    user = item.get("userId")
    if isinstance(user, dict) and user.get("_id"):
        return True
    if user is not None and not isinstance(user, dict):
        return bool(str(user).strip())
    return False


def _slim_employee_for_attendance_request(item):
    """Search row for admin Add Attendance — employee_id is Employee Mongo _id."""
    if not isinstance(item, dict):
        return item
    employee_id = _employee_mongo_id(item)
    if not employee_id or not _employee_has_linked_user(item):
        return None
    if item.get("isActive") is False or item.get("is_deleted") is True:
        return None
    first = str(item.get("firstName") or "").strip()
    last = str(item.get("lastName") or "").strip()
    name = f"{first} {last}".strip()
    row: dict = {"employee_id": employee_id}
    if name:
        row["name"] = name
        row["employeeName"] = name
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
            row["employeeUserCode"] = user["user_code"]
    elif item.get("email"):
        row["email"] = item["email"]
    if item.get("user_code"):
        row["user_code"] = item["user_code"]
        row["employeeUserCode"] = item["user_code"]
    return row


def _slim_employees_for_attendance_payload(payload):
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
    slim = []
    for x in items:
        if not isinstance(x, dict):
            continue
        row = _slim_employee_for_attendance_request(x)
        if row:
            slim.append(row)
    return {
        "success": payload.get("success"),
        "message": payload.get("message"),
        "data": {"items": slim, "count": len(slim)},
    }


def _slim_admin_day_context_payload(payload):
    if not isinstance(payload, dict):
        return payload
    data = payload.get("data") if "data" in payload else payload
    if not isinstance(data, dict):
        return payload
    out: dict = {}
    for key in (
        "employeeId",
        "userId",
        "employeeName",
        "attendanceDate",
        "hasPendingRequest",
    ):
        if key in data:
            out[key] = data[key]
    att = data.get("attendance")
    if isinstance(att, dict):
        out["attendance"] = _slim_attendance(att)
    elif att is None:
        out["attendance"] = None
    return _slim_envelope(payload, out) if "data" in payload else out


_MONTH_ONLY = re.compile(
    r"(?i)^\s*(?:(\d{4})[-/\s])?"
    r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|"
    r"nov(?:ember)?|dec(?:ember)?)"
    r"(?:[-/\s](\d{4}))?\s*$"
)
_YM = re.compile(r"^\s*(\d{4})[-/](\d{1,2})\s*$")
_MY = re.compile(r"^\s*(\d{1,2})[-/](\d{4})\s*$")


def _normalize_month(value: str, today: date | None = None) -> str | None:
    """Return YYYY-MM from natural month text. Empty → current month."""
    ref = today or date.today()
    text = " ".join(str(value or "").strip().split())
    if not text:
        return f"{ref.year:04d}-{ref.month:02d}"
    ym = _YM.match(text)
    if ym:
        year, month = int(ym.group(1)), int(ym.group(2))
        if 1 <= month <= 12:
            return f"{year:04d}-{month:02d}"
        return None
    my = _MY.match(text)
    if my:
        month, year = int(my.group(1)), int(my.group(2))
        if 1 <= month <= 12:
            return f"{year:04d}-{month:02d}"
        return None
    named = _MONTH_ONLY.match(text)
    if named:
        month = _MONTH_NAME.get(named.group(2).lower())
        year_token = named.group(1) or named.group(3)
        year = _year_from_token(year_token, ref)
        if month is None or year is None:
            return None
        return f"{year:04d}-{month:02d}"
    return None


_CRITERIA_LIST_KEYS = (
    "lateIns",
    "earlyOuts",
    "noBreakTaken",
    "tooManyBreaks",
    "forgotToClockOut",
    "threePlusLateOrEarly",
)
_CRITERIA_ROW_KEYS = (
    "employeeId",
    "employeeName",
    "userCode",
    "department",
    "date",
    "minutesLate",
    "minutesEarly",
    "breakCount",
    "lateInCount",
    "earlyOutCount",
    "forgotClockOutCount",
)


def _slim_criteria_row(item):
    if not isinstance(item, dict):
        return item
    row = {}
    for key in _CRITERIA_ROW_KEYS:
        if key in item and item[key] is not None:
            row[key] = item[key]
    return row


def _slim_criteria_payload(payload, max_rows: int = 50):
    if not isinstance(payload, dict):
        return payload
    data = payload.get("data") if "data" in payload else payload
    if not isinstance(data, dict):
        return payload
    out: dict = {}
    meta = data.get("meta")
    if isinstance(meta, dict):
        slim_meta = {}
        for key in ("month", "monthLabel"):
            if key in meta:
                slim_meta[key] = meta[key]
        if slim_meta:
            out["meta"] = slim_meta
    matrix = data.get("matrix")
    if isinstance(matrix, dict):
        out["matrix"] = dict(matrix)
    for key in _CRITERIA_LIST_KEYS:
        rows = data.get(key)
        if not isinstance(rows, list):
            continue
        slim_rows = [_slim_criteria_row(x) for x in rows if isinstance(x, dict)]
        out[key] = slim_rows[:max_rows]
        if len(slim_rows) > max_rows:
            out[f"{key}Truncated"] = True
            out[f"{key}Total"] = len(slim_rows)
    return _slim_envelope(payload, out) if "data" in payload else out


def _slim_analytics_dashboard(payload):
    if not isinstance(payload, dict):
        return payload
    data = payload.get("data") if "data" in payload else payload
    if not isinstance(data, dict):
        return payload
    out: dict = {}
    meta = data.get("meta")
    if isinstance(meta, dict):
        slim_meta = {}
        for key in ("month", "monthLabel"):
            if key in meta:
                slim_meta[key] = meta[key]
        if slim_meta:
            out["meta"] = slim_meta
    kpis = data.get("monthlyKpis")
    if isinstance(kpis, dict):
        slim_kpis = {}
        for key in ("earlyOuts", "overtimeHours", "leavesCount", "lateIns"):
            if key in kpis:
                slim_kpis[key] = kpis[key]
        out["monthlyKpis"] = slim_kpis
    return _slim_envelope(payload, out) if "data" in payload else out


def _slim_daily_chart_days(payload, count_keys: tuple[str, ...]):
    if not isinstance(payload, dict):
        return payload
    data = payload.get("data") if "data" in payload else payload
    if not isinstance(data, dict):
        return payload
    out: dict = {}
    meta = data.get("meta")
    if isinstance(meta, dict):
        slim_meta = {}
        for key in ("month", "monthLabel"):
            if key in meta:
                slim_meta[key] = meta[key]
        if slim_meta:
            out["meta"] = slim_meta
    days = data.get("days")
    if isinstance(days, list):
        slim_days = []
        for item in days:
            if not isinstance(item, dict):
                continue
            row = {}
            if "date" in item:
                row["date"] = item["date"]
            for key in count_keys:
                if key in item:
                    row[key] = item[key]
            slim_days.append(row)
        out["days"] = slim_days
    return _slim_envelope(payload, out) if "data" in payload else out


def build_attendance_tools(token: str, user_id: str, session: dict) -> list:
    """Attendance tools gated by session access when access_loaded is true."""
    client = AttendanceClient(token)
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

    tools = []

    can_view_own = _can_any(
        [
            ("attendance", "viewAttendanceLog"),
            ("adminAttendance", "viewAttendanceLog"),
        ]
    )
    can_mark = _can_any(
        [
            ("attendance", "markAttendance"),
            ("adminAttendance", "markAttendance"),
        ]
    )
    can_view_team = _can_any(
        [
            ("adminAttendance", "viewAttendanceLog"),
            ("dashboard", "viewTeamAttendance"),
        ]
    )
    can_view_own_reports = _can_any(
        [
            ("attendance", "viewOwnReportRequests"),
            ("attendance", "submitReportRequest"),
        ]
    )
    can_submit_report = _allowed("attendance", "submitReportRequest")
    can_view_approvals = _can_any(
        [
            ("adminAttendanceReport", "viewAttendanceApprovals"),
            ("adminAttendanceReport", "viewAttendanceAnalytics"),
        ]
    )
    can_manage_approvals = _allowed(
        "adminAttendanceReport", "manageAttendanceApprovals"
    )
    can_view_criteria = _allowed(
        "adminAttendanceReport", "viewAttendanceCriteria"
    )
    can_view_analytics = _allowed(
        "adminAttendanceReport", "viewAttendanceAnalytics"
    )
    can_admin_update = _allowed("adminAttendance", "updateShift")
    can_admin_delete = _allowed("adminAttendance", "regularizeEntry")
    can_bulk_delete_approvals = _allowed(
        "adminAttendanceReport", "deleteAllRecords"
    )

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

    if (not access_loaded) or can_view_own:

        @tool
        def get_today_attendance() -> str:
            """Get today's attendance session for the logged-in user (live HRMS API).
            Includes live shift fields and whether late/early reasons are required.
            Call again for every today/attendance question in the same chat.
            Reply only from this latest tool result. Never reuse an earlier today snapshot
            from chat history. Do not invent clocks, shift times, statuses, or pending flags.
            """
            if access_loaded and not can_view_own:
                return _deny("view attendance")
            if not session_user_id:
                return _as_text(
                    {
                        "success": False,
                        "message": "Logged-in user id is missing. Do not invent a user_id.",
                    }
                )
            try:
                return _as_text(
                    _slim_today_payload(
                        client.get_today(params={"user_id": session_user_id})
                    )
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def list_my_attendance(
            start_date: str = "",
            end_date: str = "",
            status: str = "",
        ) -> str:
            """List the logged-in user's attendance for a date range (live HRMS API).
            Dates: natural formats OK; tool normalizes to YYYY-MM-DD.
            For one specific day, pass that same day as both start_date and end_date.
            If dates omitted, uses the current calendar month.
            Call again for every list/day attendance question in the same chat.
            Reply only from this latest tool result. Never reuse an earlier attendance
            list or pending line from chat history. Do not invent rows or request status.
            """
            if access_loaded and not can_view_own:
                return _deny("view attendance")
            if not session_user_id:
                return _as_text(
                    {
                        "success": False,
                        "message": "Logged-in user id is missing. Do not invent a user_id.",
                    }
                )
            today = date.today()
            start = (
                _normalize_date(start_date, today)
                if str(start_date or "").strip()
                else ""
            )
            end = (
                _normalize_date(end_date, today) if str(end_date or "").strip() else ""
            )
            if str(start_date or "").strip() and not start:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "Could not understand start_date. "
                            "Use a real date like 01/12/2026."
                        ),
                    }
                )
            if str(end_date or "").strip() and not end:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "Could not understand end_date. "
                            "Use a real date like 01/12/2026."
                        ),
                    }
                )
            if not start and not end:
                start, end = _default_month_range()
            # HRMS requires both bounds; one-sided range would fall back to current month.
            if start and not end:
                end = start
            if end and not start:
                start = end
            params = {
                "user_id": session_user_id,
                "start_date": start,
                "end_date": end,
            }
            status_text = str(status or "").strip().lower()
            if status_text and status_text != "all":
                params["status"] = status_text
            try:
                return _as_text(
                    _slim_list_payload(client.list_attendance(params=params))
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.extend([get_today_attendance, list_my_attendance])

    if (not access_loaded) or can_mark:

        @tool
        def clock_attendance(
            action: str,
            late_arrival_reason: str = "",
            early_leave_reason: str = "",
            is_late: bool = False,
        ) -> str:
            """Clock action for the logged-in user (POST /api/attendance/create).
            action: work (clock in / resume), break, or clockout.
            Prefer get_today_attendance first. If requiresLateReason or
            requiresEarlyLeaveReason is true, collect that reason before confirm.
            Requires confirmation (yes). Do not invent success or shift times.
            """
            if access_loaded and not can_mark:
                return _deny("mark attendance / clock in or out")
            blocked = _need_confirm()
            if blocked:
                return blocked
            raw = str(action or "").strip().lower().replace("-", "").replace(" ", "")
            type_map = {
                "work": "work",
                "clockin": "work",
                "checkin": "work",
                "break": "break",
                "clockout": "clockout",
                "checkout": "clockout",
            }
            clock_type = type_map.get(raw)
            if clock_type not in _CLOCK_TYPES:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "action must be work (clock in), break, or clockout. "
                            "Do not invent another action."
                        ),
                    }
                )
            payload: dict = {"type": clock_type}
            if is_late and clock_type == "work":
                payload["isLate"] = True
            late_reason = " ".join(str(late_arrival_reason or "").split())
            early_reason = " ".join(str(early_leave_reason or "").split())
            if late_reason:
                payload["lateArrivalReason"] = late_reason
            if early_reason:
                payload["earlyLeaveReason"] = early_reason
            try:
                result = client.create_action(payload)
                data = result.get("data") if isinstance(result, dict) else None
                slim_data = _slim_attendance(data) if isinstance(data, dict) else data
                return _as_text(_slim_envelope(result, slim_data))
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.append(clock_attendance)

    if (not access_loaded) or can_view_team:

        @tool
        def list_team_attendance(
            start_date: str = "",
            end_date: str = "",
            search: str = "",
        ) -> str:
            """List team/org attendance (admin/dashboard flags).
            Optional start_date, end_date, search (name/email/code).
            Entry start/finish are local display (DD-MM-YYYY HH:mm), same as own attendance.
            Copy those times in the reply — do not say UTC and do not convert again.
            Reply only from this latest tool. Do not invent employee attendance or clocks.
            """
            if access_loaded and not can_view_team:
                return _deny("view team attendance")
            today = date.today()
            params: dict = {}
            if str(start_date or "").strip():
                start = _normalize_date(start_date, today)
                if not start:
                    return _as_text(
                        {
                            "success": False,
                            "message": "Could not understand start_date.",
                        }
                    )
                params["start_date"] = start
            if str(end_date or "").strip():
                end = _normalize_date(end_date, today)
                if not end:
                    return _as_text(
                        {
                            "success": False,
                            "message": "Could not understand end_date.",
                        }
                    )
                params["end_date"] = end
            if search and str(search).strip():
                params["search"] = str(search).strip()
            try:
                return _as_text(
                    _slim_list_payload(client.list_all_users(params=params or None))
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.append(list_team_attendance)

    if (not access_loaded) or can_view_own_reports:

        @tool
        def list_my_attendance_report_requests(
            status: str = "",
            request_type: str = "",
            page: int = 1,
            limit: int = 20,
        ) -> str:
            """List the logged-in user's OWN attendance report / regularization requests (live API).
            Use only when the user clearly asks for their own / my report requests.
            For org/admin pending or all requested attendance approvals, use
            list_admin_attendance_report_requests when that tool is available.
            Optional status: pending|approved|rejected. Optional request_type from live types.
            Call again for every own-report-request question in the same chat.
            Reply only from this latest tool result. Never reuse an earlier pending/approved
            status from chat history. Do not invent requests.
            """
            if access_loaded and not can_view_own_reports:
                return _deny("view attendance report requests")
            params: dict = {
                "page": max(int(page or 1), 1),
                "limit": min(max(int(limit or 20), 1), 100),
            }
            status_text = str(status or "").strip().lower()
            if status_text and status_text in _REQUEST_STATUSES:
                params["status"] = status_text
            matched_type = _match_request_type(request_type)
            if matched_type:
                params["requestType"] = matched_type
            try:
                return _as_text(
                    _slim_report_list_payload(
                        client.list_my_report_requests(params=params)
                    )
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.append(list_my_attendance_report_requests)

    if (not access_loaded) or can_submit_report:

        @tool
        def submit_attendance_report_request(
            attendance_date: str,
            reason: str,
            request_type: str = "",
            requested_entries: str = "",
            typed_regularization: bool = False,
        ) -> str:
            """Submit an attendance report / edit request for the LOGGED-IN user ONLY.

            NEVER use this tool when the user named another employee (e.g. update NN /
            add attendance for Jay). That must use admin_create_attendance_report_request
            with that employee's employee_id — this API always creates under the session user.

            Two shapes (same HRMS API / FE):
            1) DEFAULT — edit/add day Work/Break times (HRMS Request Attendance Edit):
               ALWAYS pass requested_entries JSON when the user gave any work/break clocks, e.g.
               [{"type":"work","start":"9:00 AM","end":"1:00 PM"},
                {"type":"break","start":"1:00 PM","end":"2:00 PM"},
                {"type":"work","start":"2:00 PM","end":"6:30 PM"}]
               end/finishAt null = active open session. Leave typed_regularization false.
               Do NOT pass request_type for this shape (HRMS FE omits it; BE may store a
               default Missed Check-in label — that does NOT mean typed-only / no entries).
               In replies after entry-edit success: show date, entries, reason, status —
               do not emphasize Request Type or Shift.
            2) Typed regularization ONLY when the user asked for Missed Check-in / Late Arrival /
               Missed Check-out with NO entry times: set typed_regularization=true and
               request_type; omit requested_entries.

            attendance_date: natural date OK. reason min 5 chars.
            Requires confirmation (yes). Do not invent times, entries, success, or request ids.
            """
            if access_loaded and not can_submit_report:
                return _deny("submit attendance report / edit requests")
            blocked = _need_confirm()
            if blocked:
                return blocked
            day = _normalize_date(attendance_date, date.today())
            if not day:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "Could not understand attendance_date. "
                            "Use a real date like 01/12/2026."
                        ),
                    }
                )
            note = " ".join(str(reason or "").split())
            if len(note) < 5:
                return _as_text(
                    {
                        "success": False,
                        "message": "reason must be at least 5 characters.",
                    }
                )

            entries_raw = str(requested_entries or "").strip()
            type_raw = str(request_type or "").strip()
            want_typed = bool(typed_regularization)
            if entries_raw:
                entries, err = _parse_requested_entries(entries_raw, day)
                if err:
                    return _as_text({"success": False, "message": err})
                # Match HRMS FE Request Attendance Edit: send entries only — do NOT
                # send requestType (BE defaults Missed Check-in; that is not typed-only).
                payload = {
                    "reason": note,
                    "attendanceDate": _day_start_iso(day),
                    "submittedDate": _day_start_iso(date.today().isoformat()),
                    "requestedEntries": entries,
                }
            elif want_typed:
                matched_type = _match_request_type(type_raw)
                if not matched_type:
                    return _as_text(
                        {
                            "success": False,
                            "message": (
                                "typed_regularization=true requires request_type "
                                "(Missed Check-in | Late Arrival | Missed Check-out). "
                                "If the user gave work/break times, pass requested_entries "
                                "instead and leave typed_regularization false."
                            ),
                        }
                    )
                payload = {
                    "requestType": matched_type,
                    "attendanceDate": day,
                    "reason": note,
                }
            else:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "requested_entries JSON is required for attendance edit/add "
                            "with Work/Break times. Do not invent Missed Check-in. "
                            "Only when the user asked for typed regularization with no "
                            "entry times: set typed_regularization=true and request_type."
                        ),
                    }
                )
            try:
                result = client.create_report_request(payload)
                data = result.get("data") if isinstance(result, dict) else None
                slim_data = (
                    _slim_report_request(data) if isinstance(data, dict) else data
                )
                return _as_text(_slim_envelope(result, slim_data))
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.append(submit_attendance_report_request)

    if (not access_loaded) or can_view_approvals:

        @tool
        def list_admin_attendance_report_requests(
            status: str = "",
            request_type: str = "",
            search: str = "",
            start_date: str = "",
            end_date: str = "",
            page: int = 1,
            limit: int = 20,
        ) -> str:
            """List org attendance report requests for admin approval (live API).
            Use this (not list_my_attendance_report_requests) for org/pending/all requested
            attendance approvals when this tool is available.
            Optional status pending|approved|rejected, request_type, search.
            Date range (attendanceDateFrom/To): natural dates OK.
            If both dates omitted, uses the same default as HRMS Approvals UI
            (previous calendar month start through current month end).
            Pass start_date=all (or end_date=all) for unfiltered all-dates pending/list.
            For one day, pass that day as both start_date and end_date.
            Call again for every admin approvals question. Reply only from this latest result.
            Reply columns: Employee, Applied On, Date, Working hours Before/After,
            Time Difference, Reason, Status (from appliedOn/date/workingHours*/timeDifference).
            Do not show Shift in the reply. Do not invent requests, names, or hours.
            """
            if access_loaded and not can_view_approvals:
                return _deny("view attendance approvals")
            params: dict = {
                "page": max(int(page or 1), 1),
                "limit": min(max(int(limit or 20), 1), 100),
            }
            status_text = str(status or "").strip().lower()
            if status_text and status_text in _REQUEST_STATUSES:
                params["status"] = status_text
            matched_type = _match_request_type(request_type)
            if matched_type:
                params["requestType"] = matched_type
            if search and str(search).strip():
                params["search"] = str(search).strip()

            today = date.today()
            start_raw = str(start_date or "").strip()
            end_raw = str(end_date or "").strip()
            want_all = start_raw.casefold() in ("all", "any", "*") or end_raw.casefold() in (
                "all",
                "any",
                "*",
            )
            if not want_all:
                start = _normalize_date(start_raw, today) if start_raw else ""
                end = _normalize_date(end_raw, today) if end_raw else ""
                if start_raw and not start:
                    return _as_text(
                        {
                            "success": False,
                            "message": (
                                "Could not understand start_date. "
                                "Use a real date like 01/11/2026, or all."
                            ),
                        }
                    )
                if end_raw and not end:
                    return _as_text(
                        {
                            "success": False,
                            "message": (
                                "Could not understand end_date. "
                                "Use a real date like 31/12/2026, or all."
                            ),
                        }
                    )
                if not start and not end:
                    start, end = _default_admin_report_date_range()
                if start and not end:
                    end = start
                if end and not start:
                    start = end
                params["attendanceDateFrom"] = start
                params["attendanceDateTo"] = end
            try:
                return _as_text(
                    _slim_report_list_payload(
                        client.list_admin_report_requests(params=params)
                    )
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.append(list_admin_attendance_report_requests)

    if (not access_loaded) or can_manage_approvals:

        @tool
        def update_attendance_report_request_status(
            request_id: str,
            status: str,
            reviewer_note: str = "",
        ) -> str:
            """Approve or reject an attendance report request (admin).
            request_id must be Mongo _id from the latest list_admin_attendance_report_requests.
            Identify by attendance Date + employee from that list — not Applied On alone.
            status: approved or rejected. Optional reviewer_note.
            On approved: tool loads live admin detail and sends attendanceEdit.entries
            from that request (same as HRMS UI). Reply with Approvals columns
            (Employee, Applied On, Date, Working hours Before/After, Time Difference,
            Reason, Status). Do not show Shift. Do not invent entries, ids, or hours.
            Requires confirmation (yes).
            """
            if access_loaded and not can_manage_approvals:
                return _deny("approve or reject attendance report requests")
            blocked = _need_confirm()
            if blocked:
                return blocked
            rid = str(request_id or "").strip()
            if not rid:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "request_id is required from the latest "
                            "list_admin_attendance_report_requests. Do not invent an id."
                        ),
                    }
                )
            status_text = str(status or "").strip().lower()
            if status_text not in ("approved", "rejected"):
                return _as_text(
                    {
                        "success": False,
                        "message": "status must be approved or rejected.",
                    }
                )
            payload: dict = {"status": status_text}
            note = " ".join(str(reviewer_note or "").split())
            if note:
                payload["reviewerNote"] = note

            try:
                detail = client.get_admin_report_request(rid)
                enrich = _enrich_from_admin_detail(detail)
                if status_text == "approved":
                    entries, attendance_date = _approve_entries_from_admin_detail(detail)
                    if entries:
                        edit: dict = {"entries": entries}
                        if attendance_date is not None:
                            day = _normalize_date(str(attendance_date), date.today())
                            if day:
                                edit["attendanceDate"] = _day_start_iso(day)
                            else:
                                edit["attendanceDate"] = attendance_date
                        payload["attendanceEdit"] = edit
                    # Typed requests with no entry timeline: status-only (HRMS still allows).

                result = client.update_report_request_status(rid, payload)
                data = result.get("data") if isinstance(result, dict) else None
                if isinstance(data, dict) and isinstance(data.get("request"), dict):
                    merged = {**enrich, **data["request"], "status": status_text}
                elif isinstance(data, dict):
                    merged = {**enrich, **data, "status": status_text}
                else:
                    merged = {**enrich, "status": status_text, "_id": rid}
                slim_data = _slim_report_request(merged)
                return _as_text(_slim_envelope(result, slim_data))
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def delete_admin_attendance_report_request(request_id: str) -> str:
            """Delete ONE Approvals attendance report request by Mongo _id.
            Same as HRMS Approvals row delete (not admin_delete_attendance_day).
            request_id must be _id from the latest list_admin_attendance_report_requests.
            Never invent. Never use a row number or attendance day id.
            Pending/rejected: permanently deletes the request row.
            Approved: BE revokes approval (attendance restored; request becomes rejected).
            Use for 'delete this rejected/pending request' for Employee + Date.
            For many / delete all selected → bulk_delete_admin_attendance_report_requests.
            Requires confirmation (yes).
            """
            if access_loaded and not can_manage_approvals:
                return _deny("delete attendance approval requests")
            blocked = _need_confirm()
            if blocked:
                return blocked
            rid = str(request_id or "").strip()
            if not rid:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "request_id is required from the latest "
                            "list_admin_attendance_report_requests. Do not invent an id."
                        ),
                    }
                )
            try:
                result = client.delete_admin_report_request(rid)
                data = result.get("data") if isinstance(result, dict) else None
                slim_data = (
                    _slim_report_request(data) if isinstance(data, dict) else data
                )
                return _as_text(_slim_envelope(result, slim_data))
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.extend(
            [
                update_attendance_report_request_status,
                delete_admin_attendance_report_request,
            ]
        )

    if (not access_loaded) or can_bulk_delete_approvals:

        @tool
        def bulk_delete_admin_attendance_report_requests(request_ids: str) -> str:
            """Bulk-delete Approvals attendance report requests (HRMS Delete All).
            request_ids: comma-separated Mongo _id values (or JSON array) from the
            latest list_admin_attendance_report_requests for the filter the user asked
            (e.g. all rejected). Never invent ids. Never use row numbers.
            Pending/rejected rows are deleted; approved ids are revoked by BE.
            Call list_admin_attendance_report_requests again first if ids may be stale.
            Requires confirmation (yes) naming the filter/count.
            Single row → prefer delete_admin_attendance_report_request.
            """
            if access_loaded and not can_bulk_delete_approvals:
                return _deny("bulk-delete attendance approval requests")
            blocked = _need_confirm()
            if blocked:
                return blocked
            ids = _parse_id_list(request_ids)
            if not ids:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "request_ids is required (comma-separated Mongo _ids "
                            "from the latest list_admin_attendance_report_requests)."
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
                return _as_text(client.bulk_delete_admin_report_requests(ids))
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.append(bulk_delete_admin_attendance_report_requests)

    # Approvals "+ Add Attendance" — same manageAttendanceApprovals flag as HRMS UI.
    if (not access_loaded) or can_manage_approvals:

        @tool
        def search_employees_for_attendance_request(
            search: str = "",
            limit: int = 0,
        ) -> str:
            """List/search active employees for Admin Add Attendance (Approvals flow).
            CRITICAL: when the user says add/update attendance for another/other employee
            and has not named anyone yet, call this IMMEDIATELY with empty search and show
            the live list — do not ask for name/code first (HRMS dropdown style).
            If they typed a name/code, pass that as search to narrow results.
            Returns employee_id (Employee Mongo _id) — use on day-context / create tools.
            Reply by listing name + user_code from this latest result and ask which one.
            Never invent employees or employee_id. If multiple matches, ask which one.
            """
            if access_loaded and not can_manage_approvals:
                return _deny("search employees for admin attendance requests")
            q = str(search or "").strip()
            params: dict = {"status": "active"}
            if q:
                params["search"] = q
            # Empty search (dropdown-style list): higher default page size like HRMS picker.
            default_lim = 100 if not q else 20
            lim = int(limit or 0) or default_lim
            params["limit"] = min(max(lim, 1), 100)
            params["page"] = 1
            try:
                return _as_text(
                    _slim_employees_for_attendance_payload(
                        client.list_employees(params)
                    )
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def get_admin_attendance_day_context(
            employee_id: str, attendance_date: str
        ) -> str:
            """Load live attendance snapshot for an employee+date before admin Add Attendance.
            employee_id: Employee Mongo _id from search_employees_for_attendance_request.
            attendance_date: natural date OK.
            Shows current entries and hasPendingRequest from live HRMS.
            Call again whenever employee or date changes. Never invent entries or pending flags.
            """
            if access_loaded and not can_manage_approvals:
                return _deny("view admin attendance day context")
            eid = str(employee_id or "").strip()
            if not eid:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "employee_id is required from "
                            "search_employees_for_attendance_request. Do not invent an id."
                        ),
                    }
                )
            day = _normalize_date(attendance_date, date.today())
            if not day:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "Could not understand attendance_date. "
                            "Use a real date like 02/12/2026."
                        ),
                    }
                )
            try:
                return _as_text(
                    _slim_admin_day_context_payload(
                        client.get_admin_day_context(
                            params={"employeeId": eid, "attendanceDate": day}
                        )
                    )
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def admin_create_attendance_report_request(
            employee_id: str,
            attendance_date: str,
            reason: str,
            requested_entries: str,
        ) -> str:
            """Admin Add/Update Attendance request for ANOTHER employee (PENDING).
            Same as HRMS Approvals + Add Attendance. Use whenever the user names another
            person (update NN / edit Jay's day / add attendance for X) — NOT
            submit_attendance_report_request (that always creates under the logged-in user).
            Does NOT auto-approve. Attendance changes only after approve.
            employee_id: Employee Mongo _id from search_employees_for_attendance_request
            (not User id). Never invent.
            attendance_date: natural date OK. reason min 5.
            requested_entries: JSON array like
            [{"type":"work","start":"9:17 AM","end":null}] — null end = Active session OK.
            Build entries only from get_admin_attendance_day_context snapshot + user changes.
            Never invent clocks. If hasPendingRequest is true, do not submit.
            Requires confirmation (yes).
            """
            if access_loaded and not can_manage_approvals:
                return _deny("add attendance requests for other employees")
            blocked = _need_confirm()
            if blocked:
                return blocked
            eid = str(employee_id or "").strip()
            if not eid:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "employee_id is required from "
                            "search_employees_for_attendance_request. Do not invent an id."
                        ),
                    }
                )
            day = _normalize_date(attendance_date, date.today())
            if not day:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "Could not understand attendance_date. "
                            "Use a real date like 02/12/2026."
                        ),
                    }
                )
            note = " ".join(str(reason or "").split())
            if len(note) < 5:
                return _as_text(
                    {
                        "success": False,
                        "message": "reason must be at least 5 characters.",
                    }
                )
            entries, err = _parse_requested_entries(requested_entries, day)
            if err:
                return _as_text({"success": False, "message": err})
            payload = {
                "employeeId": eid,
                "reason": note,
                "attendanceDate": _day_start_iso(day),
                "submittedDate": _day_start_iso(date.today().isoformat()),
                "requestedEntries": entries,
            }
            try:
                result = client.create_admin_report_request(payload)
                data = result.get("data") if isinstance(result, dict) else None
                slim_data = (
                    _slim_report_request(data) if isinstance(data, dict) else data
                )
                return _as_text(_slim_envelope(result, slim_data))
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.extend(
            [
                search_employees_for_attendance_request,
                get_admin_attendance_day_context,
                admin_create_attendance_report_request,
            ]
        )

    if (not access_loaded) or can_view_criteria:

        @tool
        def get_attendance_criteria(month: str = "") -> str:
            """Get admin attendance criteria for a month (live HRMS API).
            Includes Late In, Early Out, no break, too many breaks, forgot clock-out,
            and 3+ late/early matrix + employee lists.
            month: YYYY-MM or natural month (e.g. December 2026). Empty = current month.
            Call again for every criteria question. Reply only from this latest result.
            Never invent employee names, counts, or minutes.
            """
            if access_loaded and not can_view_criteria:
                return _deny("view attendance criteria")
            month_key = _normalize_month(month)
            if not month_key:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "Could not understand month. "
                            "Use YYYY-MM like 2026-12, or December 2026."
                        ),
                    }
                )
            try:
                return _as_text(
                    _slim_criteria_payload(
                        client.get_criteria(params={"month": month_key})
                    )
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.append(get_attendance_criteria)

    if (not access_loaded) or can_view_analytics:

        @tool
        def get_attendance_analytics_dashboard() -> str:
            """Attendance analytics dashboard monthly KPIs (admin).
            Returns meta + monthlyKpis (earlyOuts, overtimeHours, leavesCount, lateIns)
            from the live API for the current HRMS month.
            Reply only from this tool. Never invent KPIs.
            """
            if access_loaded and not can_view_analytics:
                return _deny("view attendance analytics")
            try:
                return _as_text(
                    _slim_analytics_dashboard(client.analytics_dashboard())
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def get_attendance_daily_chart(month: str = "") -> str:
            """Daily attendance chart counts for a month (admin analytics).
            Per day: leaveCount, presentCount, absentCount (no employee invent).
            month: YYYY-MM or natural month; empty = current month.
            Reply only from this tool. Never invent day counts.
            """
            if access_loaded and not can_view_analytics:
                return _deny("view attendance analytics")
            month_key = _normalize_month(month)
            if not month_key:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "Could not understand month. "
                            "Use YYYY-MM like 2026-12, or December 2026."
                        ),
                    }
                )
            try:
                return _as_text(
                    _slim_daily_chart_days(
                        client.analytics_daily_attendance(
                            params={"month": month_key}
                        ),
                        ("leaveCount", "presentCount", "absentCount"),
                    )
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def get_attendance_daily_time_exceptions(month: str = "") -> str:
            """Daily time-exception chart counts for a month (admin analytics).
            Per day: lateInCount, earlyOutCount, overtimeCount.
            month: YYYY-MM or natural month; empty = current month.
            Reply only from this tool. Never invent exception counts.
            """
            if access_loaded and not can_view_analytics:
                return _deny("view attendance analytics")
            month_key = _normalize_month(month)
            if not month_key:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "Could not understand month. "
                            "Use YYYY-MM like 2026-12, or December 2026."
                        ),
                    }
                )
            try:
                return _as_text(
                    _slim_daily_chart_days(
                        client.analytics_daily_time_exceptions(
                            params={"month": month_key}
                        ),
                        ("lateInCount", "earlyOutCount", "overtimeCount"),
                    )
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.extend(
            [
                get_attendance_analytics_dashboard,
                get_attendance_daily_chart,
                get_attendance_daily_time_exceptions,
            ]
        )

    if (not access_loaded) or can_admin_update:

        @tool
        def admin_update_attendance_day(
            attendance_id: str,
            reason: str,
            entries: str,
            attendance_date: str,
        ) -> str:
            """Admin direct edit of an employee's attendance day (PUT).
            Same as HRMS Admin Attendance edit — not an employee report request.
            attendance_id: Mongo attendance _id from the latest list_team_attendance
            (employee.attendance[]._id for that day). Never invent.
            attendance_date: that day's date (for parsing clocks). Natural date OK.
            reason: min 5 chars. entries: JSON array of
            [{type:work|break, start, end}] — every entry MUST have an end time
            (admin PUT does not allow open/active sessions).
            Requires confirmation (yes). Do not invent ids or times.
            """
            if access_loaded and not can_admin_update:
                return _deny("admin-edit attendance day records")
            blocked = _need_confirm()
            if blocked:
                return blocked
            aid = str(attendance_id or "").strip()
            if not aid:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "attendance_id is required from the latest "
                            "list_team_attendance. Do not invent an id."
                        ),
                    }
                )
            note = " ".join(str(reason or "").split())
            if len(note) < 5:
                return _as_text(
                    {
                        "success": False,
                        "message": "reason must be at least 5 characters.",
                    }
                )
            day = _normalize_date(attendance_date, date.today())
            if not day:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "attendance_date is required (real date like 01/12/2026) "
                            "so entry clocks map to the correct day. Do not invent a date."
                        ),
                    }
                )
            parsed, err = _parse_admin_entries(entries, day)
            if err:
                return _as_text({"success": False, "message": err})
            try:
                result = client.admin_update_attendance(
                    aid, {"reason": note, "entries": parsed}
                )
                data = result.get("data") if isinstance(result, dict) else None
                slim_data = (
                    _slim_attendance(data) if isinstance(data, dict) else data
                )
                return _as_text(_slim_envelope(result, slim_data))
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.append(admin_update_attendance_day)

    if (not access_loaded) or can_admin_delete:

        @tool
        def admin_delete_attendance_day(attendance_id: str) -> str:
            """Admin delete an employee's attendance DAY record (DELETE).
            attendance_id: Mongo _id from the latest list_team_attendance. Never invent.
            Removes the whole day record (entries and late/early flags), same as HRMS.
            NOT for Approvals pending/rejected/approved request rows — those use
            delete_admin_attendance_report_request / bulk_delete_admin_attendance_report_requests.
            Requires confirmation (yes).
            """
            if access_loaded and not can_admin_delete:
                return _deny("admin-delete attendance day records")
            blocked = _need_confirm()
            if blocked:
                return blocked
            aid = str(attendance_id or "").strip()
            if not aid:
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "attendance_id is required from the latest "
                            "list_team_attendance. Do not invent an id."
                        ),
                    }
                )
            try:
                result = client.admin_delete_attendance(aid)
                data = result.get("data") if isinstance(result, dict) else None
                slim_data = (
                    _slim_attendance(data) if isinstance(data, dict) else data
                )
                return _as_text(_slim_envelope(result, slim_data))
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.append(admin_delete_attendance_day)

    return tools
