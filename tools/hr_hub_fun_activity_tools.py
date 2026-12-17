import json
import re
from datetime import date, datetime

from langchain_core.tools import tool

from agent.state import is_confirmation_message
from core.permissions import can_access
from tools.hr_hub_fun_activity_client import (
    FUN_ACTIVITY_DAYS,
    FUN_ACTIVITY_TYPES,
    FUN_TRIP_DURATION_TYPES,
    HrHubFunActivityClient,
)
from tools.leave_client import HrmsApiError

_ISO_DATE = re.compile(r"^\s*(\d{4})-(\d{1,2})-(\d{1,2})\s*$")
_DMY_DATE = re.compile(r"^\s*(\d{1,2})[/.\-](\d{1,2})(?:[/.\-](\d{2,4}))?\s*$")
_FA_WRITE_INTENT = re.compile(
    r"(?i)\b(?:"
    r"(?:add|create|apply)\s+(?:an?\s+|the\s+|new\s+)?(?:fun\s+)?activit(?:y|ies)"
    r"|(?:update|edit)\s+(?:an?\s+|the\s+|this\s+)?(?:fun\s+)?activit(?:y|ies)"
    r"|delete\s+(?:all\s+)?(?:fun\s+)?activit(?:y|ies)"
    r")\b"
)
_FA_ADD_START = re.compile(
    r"(?i)\b(?:add|create|apply)\s+(?:an?\s+|the\s+|new\s+)?(?:fun\s+)?activit(?:y|ies)\b"
)
_PERM_DENY = "You do not have permission to manage Fun Activity records."
_FA_TYPE_NAMED = re.compile(
    r"(?i)\b(?:activity\s+type|type)\s*(?:is|:|=)?\s*("
    + "|".join(FUN_ACTIVITY_TYPES)
    + r")\b"
)
_FA_TYPE_ONLY = re.compile(
    r"(?i)^(" + "|".join(FUN_ACTIVITY_TYPES) + r")\b[.!]*$"
)
_FA_LIST_INTENT = re.compile(
    r"(?i)\b(?:show|list|view|get)\b.{0,40}\b(?:fun\s+)?activit"
)
_FA_SKIP = re.compile(
    r"(?i)^(skip|no|none|n/?a|nil|pass|not\s+now|leave\s+it|-|\.|blank|empty)\.?$"
)
_FA_SESSION_KEYS = (
    "hr_hub_fa_active",
    "hr_hub_fa_step",
    "hr_hub_fa_title",
    "hr_hub_fa_type",
    "hr_hub_fa_trip_duration",
    "hr_hub_fa_date",
    "hr_hub_fa_end_date",
    "hr_hub_fa_days",
    "hr_hub_fa_hours",
    "hr_hub_fa_mins",
    "hr_hub_fa_location",
    "hr_hub_fa_employees",
    "hr_hub_fa_cost",
    "hr_hub_fa_description",
)


def _clear_fa_add_state(session: dict) -> None:
    for key in _FA_SESSION_KEYS:
        session.pop(key, None)


def _named_activity_type(text: str) -> str | None:
    """Activity type only when the user names the type, not a Day value like Festival."""
    named = _FA_TYPE_NAMED.search(text or "")
    if named:
        return _canon_type(named.group(1))
    only = _FA_TYPE_ONLY.match((text or "").strip())
    if only:
        return _canon_type(only.group(1))
    return None


def _canon_type(value: str) -> str | None:
    low = " ".join(str(value or "").strip().split()).lower()
    for item in FUN_ACTIVITY_TYPES:
        if item.lower() == low:
            return item
    return None


def _fa_is_skip(text: str) -> bool:
    return bool(_FA_SKIP.match((text or "").strip()))


def _ask_title() -> str:
    return "Let's start adding the fun activity.\n\nFirst, please provide the **Title** of the activity."


def _ask_type() -> str:
    options = "\n".join(f"- {item}" for item in FUN_ACTIVITY_TYPES)
    return (
        "Please select the **Activity Type** from the following options:\n\n"
        f"{options}"
    )


def _ask_trip_duration() -> str:
    return (
        "Activity type is Trip. Please select the **Trip Duration**:\n\n"
        "- One Day\n"
        "- Multiple Day"
    )


def _ask_date(*, end: bool = False) -> str:
    if end:
        return "Please provide the **End Date** (format: YYYY-MM-DD, or DD/MM)."
    return "Please provide the **Activity Date** (format: YYYY-MM-DD, or DD/MM)."


def _ask_days() -> str:
    options = "\n".join(f"- {item}" for item in FUN_ACTIVITY_DAYS)
    return (
        "Please select the **Day(s)** (one or more allowed):\n\n"
        f"{options}\n\n"
        "Festival here is a Fun Activity day, not a holiday."
    )


def _ask_time() -> str:
    return (
        "Optional: provide **Time Duration** (hours and minutes), "
        "or reply **skip**."
    )


def _ask_location() -> str:
    return "Optional: provide the **Location**, or reply **skip**."


def _ask_employees() -> str:
    return "Please provide the **Number of Employees** participating (must be at least 1)."


def _ask_cost() -> str:
    return "Please provide the **Total Cost** (number, 0 or more)."


def _ask_description() -> str:
    return "Optional: provide a **Description**, or reply **skip**."


def _fa_summary(session: dict) -> str:
    atype = session.get("hr_hub_fa_type") or ""
    days = session.get("hr_hub_fa_days") or ""
    date_v = session.get("hr_hub_fa_date") or ""
    end_v = session.get("hr_hub_fa_end_date") or ""
    trip = session.get("hr_hub_fa_trip_duration") or ""
    hours = session.get("hr_hub_fa_hours", 0)
    mins = session.get("hr_hub_fa_mins", 0)
    loc = session.get("hr_hub_fa_location") or ""
    employees = session.get("hr_hub_fa_employees")
    cost = session.get("hr_hub_fa_cost")
    desc = session.get("hr_hub_fa_description") or ""
    lines = [
        f"- **Title:** {session.get('hr_hub_fa_title') or ''}",
        f"- **Activity Type:** {atype}",
    ]
    if atype == "Trip" and trip:
        label = "One Day" if trip == "oneDay" else "Multiple Day"
        lines.append(f"- **Trip Duration Type:** {label}")
    lines.append(f"- **Activity Date:** {date_v}")
    if end_v:
        lines.append(f"- **End Date:** {end_v}")
    lines.append(f"- **Days:** {days}")
    lines.append(f"- **Duration:** {hours} hours, {mins} minutes")
    if loc:
        lines.append(f"- **Location:** {loc}")
    lines.append(f"- **Participant Count:** {employees}")
    lines.append(f"- **Total Cost:** {cost}")
    if desc:
        lines.append(f"- **Description:** {desc}")
    body = "\n".join(lines)
    return (
        "Please confirm adding this fun activity with these exact details "
        "(do not invent missing values):\n\n"
        f"{body}\n\n"
        'Reply with "yes" to proceed.'
    )


def _fa_step_note(session: dict) -> str:
    step = session.get("hr_hub_fa_step") or "title"
    atype = session.get("hr_hub_fa_type")
    locked = (
        f"Collected so far — title={session.get('hr_hub_fa_title')!r}, "
        f"type={atype!r}, trip={session.get('hr_hub_fa_trip_duration')!r}, "
        f"date={session.get('hr_hub_fa_date')!r}, end={session.get('hr_hub_fa_end_date')!r}, "
        f"days={session.get('hr_hub_fa_days')!r}, "
        f"employees={session.get('hr_hub_fa_employees')!r}, "
        f"cost={session.get('hr_hub_fa_cost')!r}. "
    )
    ban = (
        "NEVER invent Day(s), Number of Employees, Total Cost, title, type, or dates. "
        "NEVER confirm or call create_fun_activity until step is ready and the user says yes. "
        "NEVER ask Per Person Expense. Festival day is NOT a holiday."
    )
    if step == "ready":
        return (
            "Fun Activity ADD is READY for confirm only. "
            + locked
            + "On yes, call create_fun_activity with EXACTLY these session values "
            "(title, activity_type, days, activity_date, participant_count, total_cost, "
            "optional location/duration/description/trip fields). "
            "Say created ONLY if create_fun_activity returns success true. "
            + ban
        )
    next_map = {
        "title": "Title",
        "type": "Activity Type",
        "trip_duration": "Trip Duration (One Day / Multiple Day)",
        "date": "Activity Date",
        "end_date": "End Date",
        "days": "Day(s): Saturday, Festival, and/or Other",
        "time": "optional Time Duration (or skip)",
        "location": "optional Location (or skip)",
        "employees": "REQUIRED Number of Employees (>=1)",
        "cost": "REQUIRED Total Cost",
        "description": "optional Description (or skip)",
    }
    nxt = next_map.get(step, step)
    trip_ban = ""
    if atype and atype != "Trip":
        trip_ban = (
            f"Activity type is already {atype} (NOT Trip). "
            "Do NOT ask Trip Duration / One Day / Multiple Day / end date. "
        )
    elif atype == "Trip":
        trip_ban = "Activity type is Trip — Trip Duration comes before the date. "
    return (
        f"Fun Activity ADD hard-step in progress. Current step={step}. "
        f"Ask ONLY the next field: {nxt}. Do not skip ahead. "
        + trip_ban
        + locked
        + ban
    )


def _parse_employees_message(text: str) -> int | None:
    labeled = re.search(
        r"(?i)(?:employees?|participants?|people|count)\s*(?:is|:|=)?\s*(\d+)",
        text or "",
    )
    if labeled:
        return _parse_int(labeled.group(1))
    only = re.match(r"^\s*(\d+)\s*$", text or "")
    if only:
        return _parse_int(only.group(1))
    return _parse_int(text)


def _parse_cost_message(text: str) -> float | None:
    labeled = re.search(
        r"(?i)(?:total\s+)?cost\s*(?:is|:|=)?\s*([0-9]+(?:\.[0-9]+)?)",
        text or "",
    )
    if labeled:
        return _parse_number(labeled.group(1))
    return _parse_number(text)


def _parse_duration_message(text: str) -> tuple[int, int] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    hours = 0
    mins = 0
    found = False
    hm = re.search(r"(?i)(\d+)\s*(?:hours?|hrs?|h)\b", raw)
    if hm:
        hours = int(hm.group(1))
        found = True
    mm = re.search(r"(?i)(\d+)\s*(?:minutes?|mins?|m)\b", raw)
    if mm:
        mins = int(mm.group(1))
        found = True
    if not found:
        colon = re.match(r"^\s*(\d{1,2})\s*:\s*(\d{1,2})\s*$", raw)
        if colon:
            hours = int(colon.group(1))
            mins = int(colon.group(2))
            found = True
        else:
            only = re.match(r"^\s*(\d+)\s*$", raw)
            if only:
                # Bare number on time step → treat as hours.
                hours = int(only.group(1))
                found = True
    if not found:
        return None
    if hours < 0 or hours > 99 or mins < 0 or mins > 59:
        return None
    return hours, mins


def _advance_after_type(session: dict) -> str:
    if session.get("hr_hub_fa_type") == "Trip":
        session["hr_hub_fa_step"] = "trip_duration"
        return _ask_trip_duration()
    session["hr_hub_fa_step"] = "date"
    return _ask_date()


def prepare_hr_hub_fun_activity_add(session: dict, message: str) -> tuple[str | None, str]:
    """Hard-step Fun Activity add: early ask each required field; never invent."""
    text = (message or "").strip()
    access = session.get("access") or {}
    access_loaded = bool(session.get("access_loaded"))
    can_fa = (not access_loaded) or can_access(access, "funActivity", "viewFunActivity")

    fa_followup = bool(session.get("hr_hub_fa_active"))
    if access_loaded and not can_fa and (_FA_WRITE_INTENT.search(text) or fa_followup):
        _clear_fa_add_state(session)
        return _PERM_DENY, ""

    if _FA_LIST_INTENT.search(text):
        _clear_fa_add_state(session)
        return None, (
            "Fun Activity LIST this turn: call list_fun_activities with empty search, "
            "empty activity_type, empty year, and empty activity_date unless the user "
            "named a filter. Reply ONLY from that latest data.items. If items is empty, "
            "say there are no records. Never reuse an older list (including a list from "
            "before a create). Never invent rows or a successful create."
        )

    if re.search(
        r"(?i)\b(?:show|list|view|get|add|create|apply)\s+(?:me\s+|my\s+|all\s+|an?\s+|the\s+|new\s+)*"
        r"(?:documents?|employee\s+of\s+(?:the\s+)?month|eom|message\s+formats?|vehicle\s+cards?)\b",
        text,
    ):
        _clear_fa_add_state(session)
        return None, ""

    if not re.search(r"(?i)\bfun\s+activit|\bactivit(?:y|ies)\b", text):
        if not session.get("hr_hub_fa_active"):
            return None, ""

    if _FA_ADD_START.search(text):
        _clear_fa_add_state(session)
        session["hr_hub_fa_active"] = True
        session["hr_hub_fa_step"] = "title"
        session["hr_hub_fa_hours"] = 0
        session["hr_hub_fa_mins"] = 0
        session.pop("hr_hub_doc_old", None)
        session.pop("hr_hub_eom_has_winner", None)
        session.pop("hr_hub_eom_period", None)
        session.pop("hr_hub_mf_active", None)
        session.pop("hr_hub_mf_step", None)
        session.pop("hr_hub_vc_active", None)
        session.pop("hr_hub_vc_step", None)
        return _ask_title(), _fa_step_note(session)

    if not session.get("hr_hub_fa_active"):
        return None, ""

    step = session.get("hr_hub_fa_step") or "title"

    # Confirm too early → re-ask the real next field (do not invent).
    if is_confirmation_message(text) and step != "ready":
        ask = {
            "title": _ask_title(),
            "type": _ask_type(),
            "trip_duration": _ask_trip_duration(),
            "date": _ask_date(),
            "end_date": _ask_date(end=True),
            "days": _ask_days(),
            "time": _ask_time(),
            "location": _ask_location(),
            "employees": _ask_employees(),
            "cost": _ask_cost(),
            "description": _ask_description(),
        }.get(step, _ask_employees())
        return (
            "Fun Activity add is not complete yet — do not confirm.\n\n" + ask,
            _fa_step_note(session),
        )

    if step == "title":
        title = " ".join(text.split())
        if not title:
            return _ask_title(), _fa_step_note(session)
        session["hr_hub_fa_title"] = title[:100]
        session["hr_hub_fa_step"] = "type"
        return _ask_type(), _fa_step_note(session)

    if step == "type":
        named = _named_activity_type(text) or _normalize_activity_type(text)
        if not named:
            return (
                "Please choose a valid Activity Type.\n\n" + _ask_type(),
                _fa_step_note(session),
            )
        session["hr_hub_fa_type"] = named
        return _advance_after_type(session), _fa_step_note(session)

    if step == "trip_duration":
        trip = _normalize_trip_duration(text)
        if not trip:
            return (
                "Please choose One Day or Multiple Day.\n\n" + _ask_trip_duration(),
                _fa_step_note(session),
            )
        session["hr_hub_fa_trip_duration"] = trip
        session["hr_hub_fa_step"] = "date"
        return _ask_date(), _fa_step_note(session)

    if step == "date":
        parsed = _normalize_date(text)
        if not parsed:
            return (
                "I could not read that date. Please use YYYY-MM-DD or DD/MM.\n\n"
                + _ask_date(),
                _fa_step_note(session),
            )
        session["hr_hub_fa_date"] = parsed
        if (
            session.get("hr_hub_fa_type") == "Trip"
            and session.get("hr_hub_fa_trip_duration") == "multipleDay"
        ):
            session["hr_hub_fa_step"] = "end_date"
            return _ask_date(end=True), _fa_step_note(session)
        session["hr_hub_fa_step"] = "days"
        return _ask_days(), _fa_step_note(session)

    if step == "end_date":
        parsed = _normalize_date(text)
        start = session.get("hr_hub_fa_date")
        if not parsed:
            return (
                "I could not read that end date. Please use YYYY-MM-DD or DD/MM.\n\n"
                + _ask_date(end=True),
                _fa_step_note(session),
            )
        if start and parsed <= start:
            return (
                "End date must be after the activity date.\n\n" + _ask_date(end=True),
                _fa_step_note(session),
            )
        session["hr_hub_fa_end_date"] = parsed
        session["hr_hub_fa_step"] = "days"
        return _ask_days(), _fa_step_note(session)

    if step == "days":
        days = _normalize_days(text)
        if not days:
            return (
                "Please choose one or more of: Saturday, Festival, Other.\n\n"
                + _ask_days(),
                _fa_step_note(session),
            )
        session["hr_hub_fa_days"] = ", ".join(days)
        session["hr_hub_fa_step"] = "time"
        return _ask_time(), _fa_step_note(session)

    if step == "time":
        if _fa_is_skip(text):
            session["hr_hub_fa_hours"] = 0
            session["hr_hub_fa_mins"] = 0
            session["hr_hub_fa_step"] = "location"
            return _ask_location(), _fa_step_note(session)
        parsed = _parse_duration_message(text)
        if parsed is None:
            return (
                "Please give hours/minutes (for example 2 hours 30 minutes), or reply skip.\n\n"
                + _ask_time(),
                _fa_step_note(session),
            )
        session["hr_hub_fa_hours"], session["hr_hub_fa_mins"] = parsed
        session["hr_hub_fa_step"] = "location"
        return _ask_location(), _fa_step_note(session)

    if step == "location":
        if _fa_is_skip(text):
            session["hr_hub_fa_location"] = ""
        else:
            loc = " ".join(text.split())
            if loc and (len(loc) < 3 or len(loc) > 255):
                return (
                    "Location must be empty/skip or 3-255 characters.\n\n"
                    + _ask_location(),
                    _fa_step_note(session),
                )
            session["hr_hub_fa_location"] = loc
        session["hr_hub_fa_step"] = "employees"
        return _ask_employees(), _fa_step_note(session)

    if step == "employees":
        count = _parse_employees_message(text)
        if count is None or count < 1:
            return (
                "Number of Employees must be an integer of at least 1.\n\n"
                + _ask_employees(),
                _fa_step_note(session),
            )
        session["hr_hub_fa_employees"] = count
        session["hr_hub_fa_step"] = "cost"
        return _ask_cost(), _fa_step_note(session)

    if step == "cost":
        cost = _parse_cost_message(text)
        if cost is None or cost < 0:
            return (
                "Total Cost must be a number of 0 or more.\n\n" + _ask_cost(),
                _fa_step_note(session),
            )
        session["hr_hub_fa_cost"] = cost
        session["hr_hub_fa_step"] = "description"
        return _ask_description(), _fa_step_note(session)

    if step == "description":
        if _fa_is_skip(text):
            session["hr_hub_fa_description"] = ""
        else:
            desc = " ".join(text.split())
            if len(desc) > 500:
                return (
                    "Description max 500 characters.\n\n" + _ask_description(),
                    _fa_step_note(session),
                )
            session["hr_hub_fa_description"] = desc
        session["hr_hub_fa_step"] = "ready"
        return _fa_summary(session), _fa_step_note(session)

    # ready — wait for yes; keep showing exact summary if user chats else.
    if is_confirmation_message(text):
        return None, _fa_step_note(session)
    return _fa_summary(session), _fa_step_note(session)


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


def _normalize_date(value: str, today: date | None = None) -> str | None:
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
    # "7th december", "7th December 2026", "7 December", "December 7 2026"
    ordinal = re.sub(r"(?i)\b(\d{1,2})(?:st|nd|rd|th)\b", r"\1", text)
    ordinal = ordinal.replace(",", " ")
    month_names = (
        "january", "february", "march", "april", "may", "june",
        "july", "august", "september", "october", "november", "december",
    )
    month_map = {name: i + 1 for i, name in enumerate(month_names)}
    month_map.update({name[:3]: i + 1 for i, name in enumerate(month_names)})
    parts = ordinal.lower().split()
    if len(parts) in (2, 3):
        day_n = month_n = year_n = None
        if parts[0].isdigit() and parts[1] in month_map:
            day_n = int(parts[0])
            month_n = month_map[parts[1]]
            if len(parts) == 3 and parts[2].isdigit():
                year_n = int(parts[2])
        elif parts[0] in month_map and parts[1].isdigit():
            month_n = month_map[parts[0]]
            day_n = int(parts[1])
            if len(parts) == 3 and parts[2].isdigit():
                year_n = int(parts[2])
        if day_n and month_n:
            year_n = year_n or ref.year
            try:
                return date(year_n, month_n, day_n).isoformat()
            except ValueError:
                return None
    # Accept "08 Dec 2026" / "8 December 2026"
    try:
        for fmt in ("%d %b %Y", "%d %B %Y", "%d-%b-%Y", "%d/%b/%Y"):
            try:
                return datetime.strptime(text, fmt).date().isoformat()
            except ValueError:
                continue
    except Exception:
        pass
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


def _normalize_activity_type(value: str) -> str | None:
    text = " ".join(str(value or "").strip().split())
    if not text:
        return None
    low = text.lower()
    for item in FUN_ACTIVITY_TYPES:
        if item.lower() == low:
            return item
    return None


def _normalize_trip_duration(value: str) -> str | None:
    text = " ".join(str(value or "").strip().lower().replace("_", " ").split())
    if not text:
        return None
    mapping = {
        "oneday": "oneDay",
        "one day": "oneDay",
        "1 day": "oneDay",
        "single day": "oneDay",
        "multipleday": "multipleDay",
        "multiple day": "multipleDay",
        "multiple days": "multipleDay",
        "multi day": "multipleDay",
        "multiday": "multipleDay",
    }
    mapped = mapping.get(text)
    if mapped:
        return mapped
    for item in FUN_TRIP_DURATION_TYPES:
        if item.lower() == text.replace(" ", ""):
            return item
    return None


def _normalize_days(value) -> list[str] | None:
    if value is None:
        return None
    if isinstance(value, list):
        raw_parts = [str(x) for x in value]
    else:
        raw_parts = re.split(r"(?:,|;|/|\||\s+&\s+|\s+and\s+)+", str(value), flags=re.IGNORECASE)
    out: list[str] = []
    for part in raw_parts:
        token = " ".join(part.strip().split())
        if not token:
            continue
        low = token.lower()
        matched = None
        for day in FUN_ACTIVITY_DAYS:
            if day.lower() == low:
                matched = day
                break
        if not matched:
            return None
        if matched not in out:
            out.append(matched)
    return out or None


def _parse_number(value) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = (
        str(value)
        .strip()
        .replace(",", "")
        .replace("₹", "")
        .replace("Rs.", "")
        .replace("INR", "")
        .strip()
    )
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def _parse_int(value) -> int | None:
    num = _parse_number(value)
    if num is None:
        return None
    if abs(num - int(num)) > 1e-9:
        return None
    return int(num)


def _slim_fun_activity(row: dict) -> dict:
    if not isinstance(row, dict):
        return {}
    rid = row.get("id") or row.get("_id")
    out = {
        "id": str(rid) if rid else None,
        "title": row.get("title"),
        "activity_type": row.get("activityType") or row.get("activity_type"),
        "days": row.get("days") or [],
        "activity_date": row.get("activityDate") or row.get("activity_date"),
        "activity_end_date": row.get("activityEndDate") or row.get("activity_end_date"),
        "activity_date_display": row.get("activityDateDisplay"),
        "trip_duration_type": row.get("tripDurationType") or row.get("trip_duration_type"),
        "location": row.get("location") or "",
        "duration_hours": row.get("durationHours"),
        "duration_minutes": row.get("durationMinutes"),
        "time_duration": row.get("timeDuration"),
        "participant_count": row.get("participantCount"),
        "total_cost": row.get("totalCost"),
        "per_person_expense": row.get("perPersonExpense"),
        "description": row.get("description") or "",
    }
    return {k: v for k, v in out.items() if v is not None and v != ""}


def _extract_items(payload) -> list:
    data = _unwrap_data(payload)
    if isinstance(data, list):
        return data
    if not isinstance(data, dict):
        return []
    for key in ("items", "user", "records"):
        val = data.get(key)
        if isinstance(val, list):
            return val
    return []


def _slim_list_payload(payload) -> dict:
    items_raw = _extract_items(payload)
    items = [_slim_fun_activity(row) for row in items_raw if isinstance(row, dict)]
    items = [row for row in items if row]
    pagination = {}
    data = _unwrap_data(payload)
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


def _build_payload(
    *,
    title: str,
    activity_type: str,
    days: str,
    activity_date: str,
    participant_count: str,
    total_cost: str,
    description: str = "",
    location: str = "",
    duration_hours: str = "0",
    duration_minutes: str = "0",
    trip_duration_type: str = "",
    activity_end_date: str = "",
    per_person_expense: str = "",
) -> tuple[dict | None, str | None]:
    title_text = " ".join(str(title or "").split())
    if not title_text:
        return None, "title is required."
    atype = _normalize_activity_type(activity_type)
    if not atype:
        return None, (
            "activity_type must be one of: " + ", ".join(FUN_ACTIVITY_TYPES)
        )
    day_list = _normalize_days(days)
    if not day_list:
        return None, (
            "days required — one or more of: " + ", ".join(FUN_ACTIVITY_DAYS)
        )
    start = _normalize_date(activity_date)
    if not start:
        return None, (
            "activity_date required. Accepted: YYYY-MM-DD, 8/12, 08/12/2026, 08 Dec 2026."
        )
    count = _parse_int(participant_count)
    if count is None or count < 1:
        return None, "participant_count (Number of Employees) must be an integer >= 1."
    cost = _parse_number(total_cost)
    if cost is None or cost < 0:
        return None, "total_cost must be a number >= 0."

    hours = _parse_int(duration_hours if str(duration_hours).strip() != "" else "0")
    mins = _parse_int(duration_minutes if str(duration_minutes).strip() != "" else "0")
    if hours is None or hours < 0 or hours > 99:
        return None, "duration_hours must be an integer 0-99."
    if mins is None or mins < 0 or mins > 59:
        return None, "duration_minutes must be an integer 0-59."

    loc = " ".join(str(location or "").split())
    if loc and (len(loc) < 3 or len(loc) > 255):
        return None, "location must be empty or 3-255 characters."

    desc = " ".join(str(description or "").split())
    if len(desc) > 500:
        return None, "description max 500 characters."

    per = _parse_number(per_person_expense) if str(per_person_expense or "").strip() else None
    if per is None:
        per = round(float(cost) / float(count), 2) if count else 0.0
    if per < 0:
        return None, "per_person_expense must be >= 0."

    payload = {
        "title": title_text[:100],
        "activityType": atype,
        "days": day_list,
        "activityDate": start,
        "participantCount": count,
        "totalCost": cost,
        "perPersonExpense": per,
        "description": desc,
        "location": loc,
        "durationHours": hours,
        "durationMinutes": mins,
    }

    if atype == "Trip":
        trip = _normalize_trip_duration(trip_duration_type) or "oneDay"
        payload["tripDurationType"] = trip
        if trip == "multipleDay":
            end = _normalize_date(activity_end_date)
            if not end:
                return None, (
                    "Trip Multiple Day requires activity_end_date after activity_date."
                )
            if end <= start:
                return None, "activity_end_date must be after activity_date."
            payload["activityEndDate"] = end
        else:
            payload["activityEndDate"] = None
    else:
        payload["tripDurationType"] = "oneDay"
        payload["activityEndDate"] = None

    return payload, None


def build_hr_hub_fun_activity_tools(token: str, session: dict) -> list:
    """HR Hub Fun Activity tools gated by session access."""
    client = HrHubFunActivityClient(token)
    access = session.get("access") or {}
    access_loaded = bool(session.get("access_loaded"))

    def _can_view() -> bool:
        if not access_loaded:
            return True
        return can_access(access, "funActivity", "viewFunActivity")

    def _can_bulk() -> bool:
        if not access_loaded:
            return True
        return can_access(access, "funActivity", "deleteAllRecords")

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
        def list_fun_activity_options() -> str:
            """List Fun Activity Activity Type, Day, and Trip Duration options from HRMS catalog.
            Call when adding/editing and the user has not named type/day/trip duration yet.
            Never invent options.
            """
            if access_loaded and not _can_view():
                return _deny("view fun activity")
            return _as_text(
                {
                    "success": True,
                    "data": {
                        "activity_types": list(FUN_ACTIVITY_TYPES),
                        "days": list(FUN_ACTIVITY_DAYS),
                        "trip_duration_types": list(FUN_TRIP_DURATION_TYPES),
                        "notes": (
                            "If activity_type is Trip, ask trip_duration_type "
                            "(oneDay/multipleDay) BEFORE dates. Multiple Day needs "
                            "activity_end_date after activity_date."
                        ),
                    },
                }
            )

        @tool
        def list_fun_activities(
            search: str = "",
            activity_type: str = "",
            year: str = "",
            activity_date: str = "",
            page: int = 1,
            limit: int = 20,
        ) -> str:
            """List HR Hub Fun Activity records.
            Show all / list all: leave search, activity_type, year, and activity_date EMPTY.
            Pass a filter only when the user named that filter.
            Call AGAIN for every list question; reply ONLY from latest data.items.
            If items is empty, say no records. Never invent rows. Never reuse an older list.
            Use before edit/delete to get record id.
            """
            if access_loaded and not _can_view():
                return _deny("view fun activity")
            params: dict = {
                "page": max(int(page or 1), 1),
                "limit": min(max(int(limit or 20), 1), 100),
            }
            if search and str(search).strip():
                params["search"] = str(search).strip()
            atype = _normalize_activity_type(activity_type) if str(activity_type or "").strip() else None
            if atype:
                params["activityType"] = atype
            elif str(activity_type or "").strip().lower() == "all":
                params["activityType"] = "all"
            if year and str(year).strip().isdigit():
                y = int(str(year).strip())
                if 2020 <= y <= 2100:
                    params["year"] = y
            if activity_date and str(activity_date).strip():
                d = _normalize_date(activity_date)
                if d:
                    params["activityDate"] = d
            try:
                payload = client.list_records(params)
                slim = _slim_list_payload(payload)
                slim["freshness"] = "LIVE_FROM_HRMS — reply only from this result"
                return _as_text(slim)
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def get_fun_activity(record_id: str) -> str:
            """Get one Fun Activity by Mongo id from the latest list. Never invent id."""
            if access_loaded and not _can_view():
                return _deny("view fun activity")
            oid = str(record_id or "").strip()
            if not oid:
                return _as_text(
                    {
                        "success": False,
                        "message": "record_id is required from the latest list_fun_activities.",
                    }
                )
            try:
                payload = client.get_record(oid)
                data = _unwrap_data(payload)
                return _as_text(
                    {
                        "success": payload.get("success") if isinstance(payload, dict) else True,
                        "message": payload.get("message") if isinstance(payload, dict) else None,
                        "data": _slim_fun_activity(data) if isinstance(data, dict) else data,
                        "freshness": "LIVE_FROM_HRMS",
                    }
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.extend([list_fun_activity_options, list_fun_activities, get_fun_activity])

        @tool
        def create_fun_activity(
            title: str,
            activity_type: str,
            days: str,
            activity_date: str,
            participant_count: str,
            total_cost: str,
            description: str = "",
            location: str = "",
            duration_hours: str = "0",
            duration_minutes: str = "0",
            trip_duration_type: str = "",
            activity_end_date: str = "",
            per_person_expense: str = "",
        ) -> str:
            """Create a Fun Activity (Add activity).
            Collect in order: title → activity_type →
            if Trip: trip_duration_type BEFORE dates → activity_date
            (and activity_end_date if Multiple Day) → days →
            optional duration/location → participant_count → total_cost →
            optional description.
            days: comma-separated Saturday|Festival|Other.
            trip_duration_type: oneDay|multipleDay only when activity_type=Trip.
            Confirm before calling. Never invent. Prefer Active HR Hub session values.
            """
            if access_loaded and not _can_view():
                return _deny("create fun activity")
            if session.get("hr_hub_fa_active") and session.get("hr_hub_fa_step") != "ready":
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "Fun Activity add is not complete yet. "
                            f"Still on step={session.get('hr_hub_fa_step')}. "
                            "Do not invent days, employees, or cost. Ask the next field only."
                        ),
                    }
                )
            blocked = _need_confirm()
            if blocked:
                return blocked
            # Hard lock: when add session is ready, use collected values (block invent).
            if session.get("hr_hub_fa_active") and session.get("hr_hub_fa_step") == "ready":
                title = session.get("hr_hub_fa_title") or title
                activity_type = session.get("hr_hub_fa_type") or activity_type
                days = session.get("hr_hub_fa_days") or days
                activity_date = session.get("hr_hub_fa_date") or activity_date
                activity_end_date = (
                    session.get("hr_hub_fa_end_date") or activity_end_date
                )
                trip_duration_type = (
                    session.get("hr_hub_fa_trip_duration") or trip_duration_type
                )
                if session.get("hr_hub_fa_employees") is not None:
                    participant_count = str(session.get("hr_hub_fa_employees"))
                if session.get("hr_hub_fa_cost") is not None:
                    total_cost = str(session.get("hr_hub_fa_cost"))
                if "hr_hub_fa_location" in session:
                    location = str(session.get("hr_hub_fa_location") or "")
                if "hr_hub_fa_description" in session:
                    description = str(session.get("hr_hub_fa_description") or "")
                if "hr_hub_fa_hours" in session:
                    duration_hours = str(session.get("hr_hub_fa_hours") or 0)
                if "hr_hub_fa_mins" in session:
                    duration_minutes = str(session.get("hr_hub_fa_mins") or 0)
            payload, err = _build_payload(
                title=title,
                activity_type=activity_type,
                days=days,
                activity_date=activity_date,
                participant_count=participant_count,
                total_cost=total_cost,
                description=description,
                location=location,
                duration_hours=duration_hours,
                duration_minutes=duration_minutes,
                trip_duration_type=trip_duration_type,
                activity_end_date=activity_end_date,
                per_person_expense=per_person_expense,
            )
            if err:
                return _as_text({"success": False, "message": err})
            try:
                result = client.create_record(payload)
                data = _unwrap_data(result)
                ok = result.get("success") if isinstance(result, dict) else True
                if ok:
                    _clear_fa_add_state(session)
                return _as_text(
                    {
                        "success": ok,
                        "message": result.get("message") if isinstance(result, dict) else None,
                        "data": _slim_fun_activity(data) if isinstance(data, dict) else data,
                        "action": "create",
                    }
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def update_fun_activity(
            record_id: str,
            title: str,
            activity_type: str,
            days: str,
            activity_date: str,
            participant_count: str,
            total_cost: str,
            description: str = "",
            location: str = "",
            duration_hours: str = "0",
            duration_minutes: str = "0",
            trip_duration_type: str = "",
            activity_end_date: str = "",
            per_person_expense: str = "",
        ) -> str:
            """Update/edit a Fun Activity by Mongo id from the latest list.
            Full body required (same as create). If user did not say what to change,
            ask first. Preserve unchanged fields from latest list/get.
            If changing to Trip, collect trip_duration_type before dates.
            Confirm before calling. Never invent id.
            """
            if access_loaded and not _can_view():
                return _deny("update fun activity")
            blocked = _need_confirm()
            if blocked:
                return blocked
            oid = str(record_id or "").strip()
            if not oid:
                return _as_text(
                    {
                        "success": False,
                        "message": "record_id is required from the latest list_fun_activities.",
                    }
                )
            # Preserve blanks from existing row when caller omitted optional fields.
            existing: dict = {}
            try:
                existing_payload = client.get_record(oid)
                existing_data = _unwrap_data(existing_payload)
                if isinstance(existing_data, dict):
                    existing = existing_data
            except HrmsApiError:
                existing = {}

            if not str(description or "").strip() and existing.get("description") is not None:
                description = str(existing.get("description") or "")
            if not str(location or "").strip() and existing.get("location") is not None:
                location = str(existing.get("location") or "")
            if (not str(duration_hours or "").strip() or duration_hours == "0") and existing.get(
                "durationHours"
            ) is not None:
                duration_hours = str(existing.get("durationHours"))
            if (not str(duration_minutes or "").strip() or duration_minutes == "0") and existing.get(
                "durationMinutes"
            ) is not None:
                duration_minutes = str(existing.get("durationMinutes"))
            if not str(trip_duration_type or "").strip() and existing.get("tripDurationType"):
                trip_duration_type = str(existing.get("tripDurationType"))
            if not str(activity_end_date or "").strip() and existing.get("activityEndDate"):
                raw_end = str(existing.get("activityEndDate"))
                activity_end_date = raw_end.split("T", 1)[0] if "T" in raw_end else raw_end

            payload, err = _build_payload(
                title=title,
                activity_type=activity_type,
                days=days,
                activity_date=activity_date,
                participant_count=participant_count,
                total_cost=total_cost,
                description=description,
                location=location,
                duration_hours=duration_hours,
                duration_minutes=duration_minutes,
                trip_duration_type=trip_duration_type,
                activity_end_date=activity_end_date,
                per_person_expense=per_person_expense,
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
                        "data": _slim_fun_activity(data) if isinstance(data, dict) else data,
                        "action": "update",
                    }
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def delete_fun_activity(record_id: str) -> str:
            """Delete one Fun Activity by Mongo id from the latest list.
            Requires confirmation. Never invent id.
            """
            if access_loaded and not _can_view():
                return _deny("delete fun activity")
            blocked = _need_confirm()
            if blocked:
                return blocked
            oid = str(record_id or "").strip()
            if not oid:
                return _as_text(
                    {
                        "success": False,
                        "message": "record_id is required from the latest list_fun_activities.",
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
                create_fun_activity,
                update_fun_activity,
                delete_fun_activity,
            ]
        )

    if _can_bulk():

        @tool
        def bulk_delete_fun_activities(record_ids: str) -> str:
            """Delete All / bulk-delete Fun Activity records.
            record_ids: comma-separated Mongo ids ONLY from list_fun_activities
            called THIS turn for the asked filter. Confirm that latest count first.
            Never invent ids. Never reuse an older chat list.
            """
            if access_loaded and not _can_bulk():
                return _deny("bulk delete fun activity")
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
                            "record_ids required from the latest list_fun_activities. "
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

        tools.append(bulk_delete_fun_activities)

    return tools
