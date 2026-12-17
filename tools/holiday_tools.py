import json
import re
from datetime import date, datetime, timedelta, timezone

from langchain_core.tools import tool

from core.permissions import can_access, can_any
from tools.holiday_client import HolidayClient
from tools.leave_client import HrmsApiError

# HRMS UI shows holiday calendar days in India time (IST, no DST).
_IST = timezone(timedelta(hours=5, minutes=30))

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


def _normalize_holiday_date(value: str, today: date | None = None) -> str | None:
    """Accept natural chat dates; return YYYY-MM-DD. Never invent day/month."""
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


def _resolve_holiday_date_year(
    date_value: str, year_value: int | None = None
) -> tuple[str, int] | str:
    """Return (YYYY-MM-DD, year) or an error message string."""
    normalized = _normalize_holiday_date(date_value)
    if not normalized:
        return (
            "Could not understand the date. "
            "Use a real date like 10/12/2026 or 2026-12-10."
        )
    date_year = int(normalized[0:4])
    year = int(year_value or 0)
    if year < 2000 or year > 2100:
        year = date_year
    if year != date_year:
        # Prefer the calendar year from the normalized date (user's spoken date).
        year = date_year
    return normalized, year


def _calendar_date(value):
    """Calendar Y-M-D in IST (Asia/Kolkata), matching HRMS UI holiday day — not UTC."""
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        text = str(value).strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            try:
                dt = datetime.strptime(text[:10], "%Y-%m-%d")
            except ValueError:
                return None
    if dt.tzinfo is not None:
        # e.g. 2026-11-07T18:30:00Z == 8 Nov 00:00 IST → show 8 Nov (UI match)
        dt = dt.astimezone(_IST).replace(tzinfo=None)
    return dt.replace(hour=0, minute=0, second=0, microsecond=0)


def _enrich_holiday(item: dict) -> dict:
    """Add weekday / display_date like UPFR UI (computed, not from API)."""
    if not isinstance(item, dict):
        return item
    row = dict(item)
    dt = _calendar_date(row.get("date"))
    if dt is None:
        return row
    row["weekday"] = dt.strftime("%A")  # Thursday
    row["display_date"] = dt.strftime("%d %b %Y") + f" ({row['weekday']})"
    return row


def _enrich_payload(payload):
    """Enrich holiday rows inside HRMS { success, data, message } responses."""
    if not isinstance(payload, dict):
        return payload
    out = dict(payload)
    data = out.get("data")
    if isinstance(data, list):
        out["data"] = [_enrich_holiday(x) if isinstance(x, dict) else x for x in data]
    elif isinstance(data, dict):
        out["data"] = _enrich_holiday(data)
    return out


def _slim_holiday(item):
    """Keep only fields the agent needs for list/update/delete replies."""
    if not isinstance(item, dict):
        return item
    row = {}
    for key in ("_id", "name", "date", "year", "weekday", "display_date"):
        if key in item:
            row[key] = item[key]
    return row


def _slim_holiday_payload(payload):
    """Slim HRMS { success, data, message } for the model (API call unchanged)."""
    if not isinstance(payload, dict):
        return payload
    out = {
        "success": payload.get("success"),
        "message": payload.get("message"),
    }
    data = payload.get("data")
    if isinstance(data, list):
        out["data"] = [_slim_holiday(x) for x in data]
    elif isinstance(data, dict):
        out["data"] = _slim_holiday(data)
    elif data is not None:
        out["data"] = data
    return out


def _today_ist() -> date:
    return datetime.now(_IST).date()


def _next_calendar_month(today: date | None = None) -> tuple[int, int]:
    """Return (year, month) for the next calendar month in IST."""
    ref = today or _today_ist()
    if ref.month == 12:
        return ref.year + 1, 1
    return ref.year, ref.month + 1


def _filter_payload_by_calendar_month(payload, year: int, month: int):
    """Keep only live holiday rows whose IST calendar date is in year/month."""
    if not isinstance(payload, dict):
        return payload
    out = dict(payload)
    data = out.get("data")
    rows = data if isinstance(data, list) else ([data] if isinstance(data, dict) else [])
    filtered = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        dt = _calendar_date(row.get("date"))
        if dt is None:
            continue
        if dt.year == int(year) and dt.month == int(month):
            filtered.append(row)
    out["data"] = filtered
    out["filter_year"] = int(year)
    out["filter_month"] = int(month)
    return out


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


def build_holiday_tools(token: str, session: dict) -> list:
    """Holiday tools gated by session access when access_loaded is true."""
    client = HolidayClient(token)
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
                ("employeeHoliday", "viewHolidays"),
                ("adminHoliday", "viewHoliday"),
            ],
        )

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
        def list_upcoming_holidays() -> str:
            """List company holidays in the next ~30 days (HRMS upcoming window).
            Use for: next holiday, upcoming holidays, soon (rolling ~30 days).
            Do NOT use for "next month" / next calendar month — use list_holidays_next_month.
            Reply only from this tool result. Do not invent holiday names or dates.
            """
            try:
                return _as_text(
                    _slim_holiday_payload(_enrich_payload(client.list_upcoming()))
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def list_holidays_next_month() -> str:
            """List company holidays in the next calendar month only (IST).
            Use for: holidays next month, any holiday next month, next month's holidays.
            Fetches live year list and keeps only that month's rows. Empty data = none.
            Do NOT use list_upcoming_holidays for next-month questions.
            Reply only from this tool result. Do not invent holidays.
            """
            try:
                year, month = _next_calendar_month()
                raw = _enrich_payload(client.list_by_year(int(year), ""))
                filtered = _filter_payload_by_calendar_month(raw, year, month)
                return _as_text(_slim_holiday_payload(filtered))
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def list_holidays_by_year(year: int, search: str = "") -> str:
            """List all company holidays for a calendar year.
            year: e.g. 2026. If the user omits year, use today's year.
            search: optional name/date text filter (e.g. Diwali).
            Use before update/delete to get holiday _id.
            Do NOT use for "next month" alone — use list_holidays_next_month.
            Reply only from this tool result. Do not invent holidays.
            """
            try:
                return _as_text(
                    _slim_holiday_payload(
                        _enrich_payload(client.list_by_year(int(year), search or ""))
                    )
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.extend(
            [list_upcoming_holidays, list_holidays_next_month, list_holidays_by_year]
        )

    if (not access_loaded) or _allowed("adminHoliday", "addHoliday"):

        @tool
        def create_holiday(name: str, date: str, year: int = 0) -> str:
            """Create a company holiday (admin).
            name: holiday title.
            date: natural OK (10/12/2026, 10 Dec 2026, 2026-12-10) — tool normalizes to YYYY-MM-DD.
            year: optional; if omitted/0, taken from the normalized date.
            Requires user confirmation (yes) before calling.
            Do not upload images from chat.
            """
            if access_loaded and not _allowed("adminHoliday", "addHoliday"):
                return _deny("create holiday")
            blocked = _need_confirm()
            if blocked:
                return blocked
            title = " ".join(str(name or "").split())
            if not title:
                return _as_text({"success": False, "message": "Holiday name is required."})
            resolved = _resolve_holiday_date_year(date, year)
            if isinstance(resolved, str):
                return _as_text({"success": False, "message": resolved})
            norm_date, norm_year = resolved
            try:
                return _as_text(
                    _slim_holiday_payload(
                        _enrich_payload(
                            client.create_holiday(title, norm_date, int(norm_year))
                        )
                    )
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.append(create_holiday)

    if (not access_loaded) or _allowed("adminHoliday", "updateHoliday"):

        @tool
        def update_holiday(
            holiday_id: str, name: str, date: str, year: int = 0
        ) -> str:
            """Update a company holiday by _id (admin).
            holiday_id: Mongo _id from the latest list_holidays_by_year / list_upcoming_holidays.
            name, date, year: new values. date natural OK (tool normalizes to YYYY-MM-DD).
            year optional; if omitted/0, taken from the normalized date.
            Requires user confirmation (yes) before calling.
            If more than one holiday matches the user's words, ask which one first.
            """
            if access_loaded and not _allowed("adminHoliday", "updateHoliday"):
                return _deny("update holiday")
            blocked = _need_confirm()
            if blocked:
                return blocked
            oid = str(holiday_id or "").strip()
            if not oid:
                return _as_text(
                    {"success": False, "message": "holiday_id is required."}
                )
            title = " ".join(str(name or "").split())
            if not title:
                return _as_text({"success": False, "message": "Holiday name is required."})
            resolved = _resolve_holiday_date_year(date, year)
            if isinstance(resolved, str):
                return _as_text({"success": False, "message": resolved})
            norm_date, norm_year = resolved
            try:
                return _as_text(
                    _slim_holiday_payload(
                        _enrich_payload(
                            client.update_holiday(
                                oid,
                                title,
                                norm_date,
                                int(norm_year),
                            )
                        )
                    )
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.append(update_holiday)

    if (not access_loaded) or _allowed("adminHoliday", "deleteHoliday"):

        @tool
        def delete_holiday(holiday_id: str) -> str:
            """Delete (soft-delete) a company holiday by _id (admin).
            holiday_id from the latest holiday list tool result.
            Requires user confirmation (yes) before calling.
            If more than one match, ask which one first. Do not use leave delete tools.
            """
            if access_loaded and not _allowed("adminHoliday", "deleteHoliday"):
                return _deny("delete holiday")
            blocked = _need_confirm()
            if blocked:
                return blocked
            try:
                return _as_text(client.delete_holiday(str(holiday_id).strip()))
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.append(delete_holiday)

    return tools