"""Dashboard module — read-only, permission-wise cards. Additive; no clock/layout writes."""

from __future__ import annotations

import json
import re
from calendar import monthrange
from datetime import date, datetime, timedelta

from langchain_core.tools import tool

from core.permissions import can_access, can_any
from tools.attendance_client import AttendanceClient
from tools.dashboard_client import DashboardClient
from tools.holiday_client import HolidayClient
from tools.leave_client import HrmsApiError, LeaveClient
from tools.support_client import SupportClient

_DASHBOARD_INTENT = re.compile(
    r"(?i)\b(?:dashboard|dash\s*board|my\s+dashboard|home\s+dashboard)\b"
)
_DASHBOARD_WRITE = re.compile(
    r"(?i)\b(?:clock\s*in|clock\s*out|start\s+break|end\s+break|mark\s+attendance|"
    r"edit\s+dashboard|save\s+layout|reset\s+dashboard|reorder\s+widgets?)\b"
)

_CARD_IDS = (
    "attendanceChart",
    "teamAttendance",
    "hiringPipeline",
    "leaveRequest",
    "slackId",
    "supportTickets",
    "quickLinks",
    "hub",
    "employeesOnLeave",
    "upcomingBirthdays",
    "upcomingHolidays",
)

_CARD_ALIASES = {
    "attendance": "attendanceChart",
    "attendance chart": "attendanceChart",
    "timing": "attendanceChart",
    "my timing": "attendanceChart",
    "team attendance": "teamAttendance",
    "team": "teamAttendance",
    "hiring": "hiringPipeline",
    "interviews": "hiringPipeline",
    "recent interviews": "hiringPipeline",
    "hiring pipeline": "hiringPipeline",
    "leave": "leaveRequest",
    "leave request": "leaveRequest",
    "leave requests": "leaveRequest",
    "slack": "slackId",
    "slack id": "slackId",
    "slack ids": "slackId",
    "support": "supportTickets",
    "support tickets": "supportTickets",
    "tickets": "supportTickets",
    "quick links": "quickLinks",
    "quick link": "quickLinks",
    "hub": "hub",
    "employees on leave": "employeesOnLeave",
    "on leave": "employeesOnLeave",
    "birthdays": "upcomingBirthdays",
    "upcoming birthdays": "upcomingBirthdays",
    "birthday": "upcomingBirthdays",
    "holidays": "upcomingHolidays",
    "upcoming holidays": "upcomingHolidays",
    "holiday": "upcomingHolidays",
}

_MAX_ITEMS = 10
_PERM_DENY = "You do not have permission to view this Dashboard card."
_READ_ONLY = (
    "Dashboard in the agent is read-only. "
    "Clock in/out/break stays in the Attendance module. "
    "Layout edit is only in the HRMS Dashboard UI."
)


def prepare_dashboard(session: dict, message: str) -> tuple[str | None, str]:
    """Early notes for dashboard turns. No invent writes."""
    text = (message or "").strip()
    if not (
        _DASHBOARD_INTENT.search(text)
        or str(session.get("agent_module") or "").strip().lower() == "dashboard"
    ):
        return None, ""

    if _DASHBOARD_WRITE.search(text) and not re.search(
        r"(?i)\b(?:show|list|view|get|see|summary|cards?)\b", text
    ):
        return _READ_ONLY, (
            "Dashboard agent is READ-ONLY. Do not invent clock or layout writes. "
            "For clock in/out tell the user to use the Attendance module. "
            "For card data call list_my_dashboard_cards / get_dashboard_summary / get_dashboard_card."
        )

    return None, (
        "Dashboard READ this turn: call list_my_dashboard_cards and/or get_dashboard_summary "
        "(or get_dashboard_card for one card). Reply ONLY from latest tool results. "
        "Show only cards the user can access. Never invent counts, people, or tickets. "
        "READ-ONLY — no clock in/out, no layout save."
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


def _month_range(today: date | None = None) -> tuple[str, str]:
    ref = today or date.today()
    start = ref.replace(day=1)
    end = ref.replace(day=monthrange(ref.year, ref.month)[1])
    return start.isoformat(), end.isoformat()


def _parse_dt(value) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            return datetime.strptime(text[:19], "%Y-%m-%dT%H:%M:%S")
        except ValueError:
            return None


def _resolve_card_id(raw: str) -> str | None:
    text = (raw or "").strip()
    if not text:
        return None
    if text in _CARD_IDS:
        return text
    key = re.sub(r"\s+", " ", text.lower())
    if key in _CARD_ALIASES:
        return _CARD_ALIASES[key]
    compact = key.replace(" ", "")
    for cid in _CARD_IDS:
        if compact == cid.lower():
            return cid
    return None


def _card_availability(access: dict | None, access_loaded: bool) -> dict[str, bool]:
    """Match UPFR widgetCatalog.js isAvailable rules."""
    if not access_loaded:
        return {cid: True for cid in _CARD_IDS}

    def dash(flag: str) -> bool:
        return can_access(access, "dashboard", flag)

    can_view_att = can_any(
        access,
        [
            ("attendance", "viewAttendanceLog"),
            ("adminAttendance", "viewAttendanceLog"),
        ],
    )
    return {
        "attendanceChart": dash("viewAttendanceChart") and can_view_att,
        "teamAttendance": dash("viewTeamAttendance"),
        "hiringPipeline": dash("viewHiringPipeline")
        and can_access(access, "jobApplications", "viewJobApplications"),
        "leaveRequest": dash("viewLeaveRequest")
        and can_any(
            access,
            [
                ("adminLeave", "viewLeaveRequests"),
                ("employeeLeave", "viewOwnLeave"),
            ],
        ),
        "slackId": dash("viewSlackId") and can_access(access, "hub", "viewSlackIds"),
        "supportTickets": dash("viewSupportTickets"),
        "quickLinks": dash("viewQuickLinks"),
        "hub": dash("viewHub"),
        "employeesOnLeave": dash("viewEmployeesOnLeave"),
        "upcomingBirthdays": dash("viewUpcomingBirthdays"),
        "upcomingHolidays": dash("viewUpcomingHolidays"),
    }


def _has_work_entry(row: dict) -> bool:
    entries = row.get("entries") if isinstance(row.get("entries"), list) else []
    return any(
        isinstance(e, dict) and str(e.get("type") or "").lower() == "work" for e in entries
    )


def _slim_attendance_chart(payload) -> dict:
    """Match Dashboard calendar footer: Present / Holiday / Leave / Late Arrival."""
    data = _unwrap_data(payload)
    if not isinstance(data, dict):
        return {"raw_type": type(data).__name__}
    attendance = data.get("attendance") if isinstance(data.get("attendance"), list) else []
    leaves = data.get("leaves") if isinstance(data.get("leaves"), list) else []
    holidays = data.get("holidays") if isinstance(data.get("holidays"), list) else []

    # Same rules as UPFR Calendar.jsx presentCount / lateArrivalCount.
    present = 0
    late = 0
    samples = []
    for row in attendance:
        if not isinstance(row, dict):
            continue
        has_work = _has_work_entry(row)
        if has_work:
            present += 1
        if row.get("lateArrival") is True and has_work:
            late += 1
        if len(samples) < 8:
            status = str(row.get("attendanceStatus") or row.get("status") or "")
            samples.append(
                {
                    "date": row.get("date") or row.get("shiftDate"),
                    "status": status or None,
                    "lateArrival": bool(row.get("lateArrival") is True),
                    "totalWorkDuration": row.get("totalWorkDuration"),
                    "totalBreakDuration": row.get("totalBreakDuration"),
                }
            )

    leave_count = len(leaves)
    holiday_count = len(holidays)
    return {
        "monthDaysWithAttendance": len(attendance),
        "presentCount": present,
        "lateArrivalCount": late,
        "leaveCount": leave_count,
        "holidayCount": holiday_count,
        "sampleDays": samples,
    }


def _slim_team_row(row: dict) -> dict:
    """Match Dashboard Team Attendance row shape (UPFR mapEmployeeAttendanceRow)."""
    emp = row.get("employee") if isinstance(row.get("employee"), dict) else {}
    user = row.get("user") if isinstance(row.get("user"), dict) else {}
    user_id = row.get("userId") if isinstance(row.get("userId"), dict) else {}
    analytics = row.get("analytics") if isinstance(row.get("analytics"), dict) else {}
    employment = (
        row.get("current_employment")
        if isinstance(row.get("current_employment"), dict)
        else {}
    )
    name = (
        " ".join(
            str(x).strip()
            for x in (row.get("firstName"), row.get("lastName"))
            if x
        ).strip()
        or emp.get("fullName")
        or " ".join(
            str(x).strip()
            for x in (emp.get("firstName"), emp.get("lastName"))
            if x
        ).strip()
        or user.get("name")
        or user_id.get("name")
        or row.get("name")
        or row.get("fullName")
    )
    email = (
        row.get("email")
        or user_id.get("email")
        or user.get("email")
        or emp.get("email")
    )
    dept = (
        employment.get("department")
        or emp.get("department")
        or row.get("department")
    )
    if isinstance(dept, dict):
        dept = dept.get("name") or dept.get("title")
    raw_days = analytics.get("daysPresent")
    try:
        days_i = int(raw_days or 0)
    except (TypeError, ValueError):
        days_i = 0
    return {
        "name": name or None,
        "email": email or None,
        "department": dept or None,
        "daysPresent": days_i,
        "totalWorkHours": analytics.get("totalWorkHours"),
        "totalBreakHours": analytics.get("totalBreakHours"),
        "earlyLeaves": analytics.get("earlyLeaves"),
    }


def _slim_leave_row(row: dict) -> dict:
    emp = row.get("employee_id") if isinstance(row.get("employee_id"), dict) else {}
    ltype = row.get("leave_type_id") if isinstance(row.get("leave_type_id"), dict) else {}
    name = " ".join(
        str(x).strip()
        for x in (emp.get("firstName"), emp.get("lastName"))
        if x
    ).strip() or emp.get("name")
    return {
        "employee": name or None,
        "leaveType": ltype.get("leave_name") or ltype.get("name"),
        "start": row.get("start_date_time") or row.get("start_date"),
        "end": row.get("end_date_time") or row.get("end_date"),
        "duration": row.get("leaveTimeDuration"),
        "status": row.get("leave_status") or row.get("status"),
        "reason": (str(row.get("reason") or "")[:120] or None),
    }


def _slim_on_leave_row(row: dict) -> dict:
    return {
        "name": " ".join(
            str(x).strip()
            for x in (row.get("first_name"), row.get("last_name"))
            if x
        ).strip()
        or None,
        "userCode": row.get("user_code"),
        "position": row.get("position"),
        "leaveType": row.get("leave_type_name"),
        "leaveDate": row.get("leave_date"),
        "duration": row.get("leaveTimeDuration"),
        "status": row.get("leave_status"),
    }


def _slim_birthday_row(row: dict) -> dict:
    return {
        "name": " ".join(
            str(x).strip()
            for x in (row.get("first_name"), row.get("last_name"))
            if x
        ).strip()
        or None,
        "position": row.get("position"),
        "dob": row.get("dob"),
        "birthdayDate": row.get("birthday_date"),
        "daysUntil": row.get("days_until_birthday"),
    }


def _slim_holiday_row(row: dict) -> dict:
    return {
        "name": row.get("name"),
        "date": row.get("date"),
        "year": row.get("year"),
        "iconKey": row.get("iconKey"),
    }


def _slim_slack_row(row: dict) -> dict:
    return {
        "fullName": row.get("fullName") or row.get("name"),
        "userCode": row.get("userCode") or row.get("user_code"),
        "department": row.get("department"),
        "position": row.get("position"),
    }


def _slim_ticket_row(row: dict) -> dict:
    created = row.get("created_by") if isinstance(row.get("created_by"), dict) else {}
    cat = row.get("category_id") if isinstance(row.get("category_id"), dict) else {}
    sub = row.get("subcategory_id") if isinstance(row.get("subcategory_id"), dict) else {}
    return {
        "ticketId": row.get("ticket_id") or row.get("_id"),
        "createdBy": created.get("name") or created.get("email"),
        "category": cat.get("title") or cat.get("name"),
        "subcategory": sub.get("title") or sub.get("name"),
        "priority": row.get("priority"),
        "status": row.get("status"),
        "createdAt": row.get("createdAt"),
    }


def _interview_rows(payload) -> list[dict]:
    data = _unwrap_data(payload)
    apps = []
    if isinstance(data, dict):
        apps = data.get("applications") if isinstance(data.get("applications"), list) else []
    elif isinstance(data, list):
        apps = data

    now = datetime.now().astimezone() if datetime.now().tzinfo else datetime.now()
    today = now.date()
    tomorrow = today + timedelta(days=1)
    out = []
    for app in apps:
        if not isinstance(app, dict):
            continue
        events = app.get("scheduleEvents") if isinstance(app.get("scheduleEvents"), list) else []
        for ev in events:
            if not isinstance(ev, dict):
                continue
            when = _parse_dt(ev.get("scheduledAt"))
            if not when:
                continue
            day = when.date()
            if day not in (today, tomorrow):
                continue
            out.append(
                {
                    "candidate": app.get("name"),
                    "phone": app.get("phone"),
                    "position": app.get("position"),
                    "experience": app.get("experience"),
                    "stage": ev.get("stage") or app.get("status"),
                    "scheduledAt": ev.get("scheduledAt"),
                    "when": "today" if day == today else "tomorrow",
                }
            )
            if len(out) >= _MAX_ITEMS:
                return out
    return out


def build_dashboard_tools(token: str, user_id: str, session: dict) -> list:
    """Read-only dashboard tools gated by dashboard.* (+ module) flags."""
    dash = DashboardClient(token)
    attendance = AttendanceClient(token)
    leave = LeaveClient(token)
    holiday = HolidayClient(token)
    support = SupportClient(token)

    access = session.get("access") or {}
    access_loaded = bool(session.get("access_loaded"))
    session_user_id = str(user_id or "").strip()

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

    def _availability() -> dict[str, bool]:
        return _card_availability(access, access_loaded)

    def _fetch_card(card_id: str) -> dict:
        avail = _availability()
        if not avail.get(card_id):
            return {
                "card": card_id,
                "available": False,
                "message": _PERM_DENY,
            }

        start, end = _month_range()

        if card_id == "attendanceChart":
            payload = attendance.list_attendance(
                params={
                    "user_id": session_user_id,
                    "start_date": start,
                    "end_date": end,
                }
            )
            today_payload = attendance.get_today(params={"user_id": session_user_id})
            today_data = _unwrap_data(today_payload)
            return {
                "card": card_id,
                "available": True,
                "title": "Your timing for this month",
                "month": {"start_date": start, "end_date": end},
                "summary": _slim_attendance_chart(payload),
                "today": today_data if isinstance(today_data, dict) else {"value": today_data},
            }

        if card_id == "teamAttendance":
            payload = attendance.list_all_users(
                params={
                    "start_date": start,
                    "end_date": end,
                    "account_category": "active",
                    "employee_id": "all",
                    "punctuality": "all",
                }
            )
            data = _unwrap_data(payload)
            employees = []
            if isinstance(data, dict):
                employees = (
                    data.get("employees")
                    if isinstance(data.get("employees"), list)
                    else []
                )
            elif isinstance(data, list):
                employees = data
            slim_all = [
                _slim_team_row(row) for row in employees if isinstance(row, dict)
            ]
            # UI-like: people with present days first (fix: first N zeros hid Jay/N N).
            slim_all.sort(
                key=lambda r: (
                    -int(r.get("daysPresent") or 0),
                    str(r.get("name") or "").lower(),
                )
            )
            with_present = [r for r in slim_all if int(r.get("daysPresent") or 0) > 0]
            zero_present = [r for r in slim_all if int(r.get("daysPresent") or 0) <= 0]
            # Always include EVERY present>0 row; only truncate zero-present tails.
            items = with_present + zero_present[: max(0, _MAX_ITEMS)]
            return {
                "card": card_id,
                "available": True,
                "title": "Team Attendance",
                "month": {"start_date": start, "end_date": end},
                "count": len(slim_all),
                "presentEmployeesCount": len(with_present),
                "zeroPresentCount": len(zero_present),
                "items": items,
                "truncated": len(zero_present) > _MAX_ITEMS,
                "note": (
                    "Reply with name + daysPresent for every item where daysPresent > 0. "
                    "Never invent names or say names are unavailable when items include name. "
                    "Zero-present rows may be truncated."
                ),
            }

        if card_id == "leaveRequest":
            can_admin = (not access_loaded) or can_access(
                access, "adminLeave", "viewLeaveRequests"
            )
            if can_admin:
                payload = leave.list_leave_requests(
                    params={"start_date": start, "end_date": end}
                )
            else:
                payload = leave.list_my_leaves(
                    session_user_id,
                    params={"start_date": start, "end_date": end},
                )
            data = _unwrap_data(payload)
            rows = data if isinstance(data, list) else []
            if isinstance(data, dict):
                rows = data.get("items") if isinstance(data.get("items"), list) else []
            # Prefer pending for dashboard-style view when status present.
            pending = [
                r
                for r in rows
                if isinstance(r, dict)
                and str(r.get("leave_status") or r.get("status") or "").lower()
                == "pending"
            ]
            use_rows = pending if pending else [r for r in rows if isinstance(r, dict)]
            items = [_slim_leave_row(r) for r in use_rows[:_MAX_ITEMS]]
            return {
                "card": card_id,
                "available": True,
                "title": "Leave Requests",
                "scope": "team" if can_admin else "own",
                "month": {"start_date": start, "end_date": end},
                "count": len(use_rows),
                "items": items,
                "truncated": len(use_rows) > len(items),
            }

        if card_id == "employeesOnLeave":
            payload = dash.employees_on_leave(
                params={"start_date": start, "end_date": end}
            )
            data = _unwrap_data(payload)
            rows = data if isinstance(data, list) else []
            if isinstance(data, dict):
                rows = (
                    data.get("items")
                    if isinstance(data.get("items"), list)
                    else data.get("employees")
                    if isinstance(data.get("employees"), list)
                    else []
                )
            items = [
                _slim_on_leave_row(r) for r in rows[:_MAX_ITEMS] if isinstance(r, dict)
            ]
            return {
                "card": card_id,
                "available": True,
                "title": "Employees On Leave",
                "count": len(rows) if isinstance(rows, list) else len(items),
                "items": items,
                "truncated": isinstance(rows, list) and len(rows) > len(items),
            }

        if card_id == "upcomingBirthdays":
            payload = dash.upcoming_birthdays()
            data = _unwrap_data(payload)
            rows = data if isinstance(data, list) else []
            if isinstance(data, dict):
                rows = data.get("items") if isinstance(data.get("items"), list) else []
            items = [
                _slim_birthday_row(r) for r in rows[:_MAX_ITEMS] if isinstance(r, dict)
            ]
            return {
                "card": card_id,
                "available": True,
                "title": "Upcoming Birthdays",
                "count": len(rows) if isinstance(rows, list) else len(items),
                "items": items,
                "truncated": isinstance(rows, list) and len(rows) > len(items),
            }

        if card_id == "upcomingHolidays":
            payload = holiday.list_upcoming()
            data = _unwrap_data(payload)
            rows = data if isinstance(data, list) else []
            if isinstance(data, dict):
                rows = data.get("items") if isinstance(data.get("items"), list) else []
            items = [
                _slim_holiday_row(r) for r in rows[:_MAX_ITEMS] if isinstance(r, dict)
            ]
            return {
                "card": card_id,
                "available": True,
                "title": "Upcoming Holidays",
                "count": len(rows) if isinstance(rows, list) else len(items),
                "items": items,
                "truncated": isinstance(rows, list) and len(rows) > len(items),
            }

        if card_id == "hiringPipeline":
            payload = dash.list_job_applications(params={"page": 1, "limit": 100})
            items = _interview_rows(payload)
            return {
                "card": card_id,
                "available": True,
                "title": "Recent Interviews",
                "count": len(items),
                "items": items,
                "note": "Today and tomorrow interviews only (same as Dashboard UI filter).",
            }

        if card_id == "slackId":
            payload = dash.list_slack_ids()
            data = _unwrap_data(payload)
            rows = []
            if isinstance(data, dict):
                rows = data.get("items") if isinstance(data.get("items"), list) else []
            elif isinstance(data, list):
                rows = data
            items = [
                _slim_slack_row(r) for r in rows[:_MAX_ITEMS] if isinstance(r, dict)
            ]
            return {
                "card": card_id,
                "available": True,
                "title": "Slack IDs",
                "count": len(rows) if isinstance(rows, list) else len(items),
                "items": items,
                "truncated": isinstance(rows, list) and len(rows) > len(items),
            }

        if card_id == "supportTickets":
            can_admin = (not access_loaded) or can_access(
                access, "adminSupport", "viewAdminTickets"
            )
            params = {"page": 1, "limit": 50, "status": "open,in_progress"}
            if can_admin:
                payload = support.list_admin_tickets(params=params)
            else:
                if access_loaded and not can_access(
                    access, "employeeSupport", "viewTickets"
                ):
                    return {
                        "card": card_id,
                        "available": False,
                        "message": _PERM_DENY,
                    }
                payload = support.list_my_tickets(params=params)
            data = _unwrap_data(payload)
            rows = []
            if isinstance(data, dict):
                rows = data.get("items") if isinstance(data.get("items"), list) else []
            elif isinstance(data, list):
                rows = data
            items = [
                _slim_ticket_row(r) for r in rows[:_MAX_ITEMS] if isinstance(r, dict)
            ]
            return {
                "card": card_id,
                "available": True,
                "title": "Support Tickets",
                "scope": "admin" if can_admin else "own",
                "count": len(rows) if isinstance(rows, list) else len(items),
                "items": items,
                "truncated": isinstance(rows, list) and len(rows) > len(items),
            }

        if card_id in ("quickLinks", "hub"):
            return {
                "card": card_id,
                "available": True,
                "title": "Quick Links" if card_id == "quickLinks" else "Hub",
                "kind": "navigation",
                "message": (
                    "This Dashboard card is a navigation shortcut in the HRMS UI. "
                    "Open the Dashboard in HRMS to use the links. "
                    "No inventable list payload beyond this permission-gated note."
                ),
            }

        return {
            "card": card_id,
            "available": False,
            "message": f"Unknown Dashboard card: {card_id}",
        }

    tools = []

    @tool
    def list_my_dashboard_cards() -> str:
        """List Dashboard cards the logged-in user can see (permission-wise).
        Call for: my dashboard, which dashboard cards, dashboard permissions.
        Reply only from this result. Never invent cards the user cannot access.
        """
        avail = _availability()
        cards = []
        titles = {
            "attendanceChart": "Your timing for this month",
            "teamAttendance": "Team Attendance",
            "hiringPipeline": "Recent Interviews",
            "leaveRequest": "Leave Requests",
            "slackId": "Slack IDs",
            "supportTickets": "Support Tickets",
            "quickLinks": "Quick Links",
            "hub": "Hub",
            "employeesOnLeave": "Employees On Leave",
            "upcomingBirthdays": "Upcoming Birthdays",
            "upcomingHolidays": "Upcoming Holidays",
        }
        for cid in _CARD_IDS:
            if avail.get(cid):
                cards.append({"id": cid, "title": titles.get(cid, cid)})
        return _as_text(
            {
                "success": True,
                "data": {
                    "cards": cards,
                    "count": len(cards),
                    "readOnly": True,
                },
                "message": (
                    "Permission-filtered Dashboard cards only. "
                    "Use get_dashboard_summary or get_dashboard_card for live data."
                ),
            }
        )

    tools.append(list_my_dashboard_cards)

    @tool
    def get_dashboard_summary() -> str:
        """Fetch a slim live summary for EVERY Dashboard card this user can access.
        Use for: show my dashboard, dashboard summary, dashboard overview.
        Reply ONLY from this latest tool. Skip cards with available=false.
        Never invent people, counts, or tickets. Read-only.
        """
        avail = _availability()
        if access_loaded and not any(avail.values()):
            return _deny("view any Dashboard cards")
        cards = []
        errors = []
        for cid in _CARD_IDS:
            if not avail.get(cid):
                continue
            try:
                cards.append(_fetch_card(cid))
            except HrmsApiError as exc:
                errors.append(
                    {
                        "card": cid,
                        "success": False,
                        "message": exc.message,
                        "status_code": exc.status_code,
                    }
                )
        return _as_text(
            {
                "success": True,
                "data": {
                    "cards": cards,
                    "errors": errors,
                    "readOnly": True,
                },
                "message": (
                    "Live Dashboard summary for permitted cards only. "
                    "Do not invent missing cards."
                ),
            }
        )

    tools.append(get_dashboard_summary)

    @tool
    def get_dashboard_card(card: str) -> str:
        """Fetch one Dashboard card by id or name (permission-gated).
        card examples: attendanceChart, teamAttendance, hiringPipeline, leaveRequest,
        slackId, supportTickets, quickLinks, hub, employeesOnLeave,
        upcomingBirthdays, upcomingHolidays — or aliases like birthdays, holidays.
        Only use on a Dashboard turn (user said dashboard in this message).
        Reply ONLY from this latest tool. Never invent rows.
        """
        card_id = _resolve_card_id(card)
        if not card_id:
            return _as_text(
                {
                    "success": False,
                    "message": (
                        "Unknown Dashboard card. Use list_my_dashboard_cards for valid ids."
                    ),
                }
            )
        avail = _availability()
        if access_loaded and not avail.get(card_id):
            return _deny(f"view Dashboard card '{card_id}'")
        try:
            return _as_text(
                {
                    "success": True,
                    "data": _fetch_card(card_id),
                    "message": "Live Dashboard card data. Reply only from this result.",
                }
            )
        except HrmsApiError as exc:
            return _error_text(exc)

    tools.append(get_dashboard_card)

    return tools
