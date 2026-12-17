import re
from datetime import date

from langchain_core.messages import AIMessage, HumanMessage
from langchain_openai import ChatOpenAI
from langgraph.prebuilt import create_react_agent

from agent.prompts import build_leave_prompt
from agent.state import (
    clear_leave_request,
    get_session,
    is_apply_leave_for_other_request,
    is_confirmation_message,
    is_leave_list_request,
    is_my_own_leave_list_request,
    match_half_choice,
    note_user_message,
)
from core.chat_db import (
    AGENT_KEY_HRMS,
    assert_session_owner,
    load_chat_messages,
    save_chat_message,
)
from core.config import settings
from core.permissions import can_access
from tools.attendance_tools import build_attendance_tools
from tools.dashboard_tools import build_dashboard_tools, prepare_dashboard
from tools.device_tools import build_device_tools
from tools.holiday_tools import build_holiday_tools
from tools.hr_hub_documents_tools import (
    build_hr_hub_documents_tools,
    prepare_hr_hub_document_add,
)
from tools.hr_hub_employee_of_month_tools import (
    build_hr_hub_employee_of_month_tools,
    prepare_hr_hub_eom_add,
)
from tools.hr_hub_fun_activity_tools import (
    build_hr_hub_fun_activity_tools,
    prepare_hr_hub_fun_activity_add,
)
from tools.hr_hub_message_format_tools import (
    build_hr_hub_message_format_tools,
    prepare_hr_hub_message_format_add,
)
from tools.hr_hub_vehicle_cards_tools import (
    build_hr_hub_vehicle_cards_tools,
    prepare_hr_hub_vehicle_card_add,
)
from tools.hr_hub_upcoming_birthdays_tools import (
    build_hr_hub_upcoming_birthdays_tools,
    prepare_hr_hub_upcoming_birthdays,
)
from tools.leave_client import HrmsApiError, LeaveClient
from tools.leave_tools import build_leave_tools, full_clock_note, half_clock_note
from tools.overtime_tools import build_overtime_tools
from tools.support_tools import build_support_tools, support_priority_prompt_note

_YES = re.compile(r"^(yes|yeah|yep|ok|okay|confirm|sure)\b[.!]*$", re.IGNORECASE)
_FULL_DAY = re.compile(r"\bfull[\s-]?day\b", re.IGNORECASE)
_HOURLY = re.compile(r"\bhourly\b", re.IGNORECASE)
_MODULE_SUPPORT = re.compile(
    r"\b(support\s*ticket|support|ticket|tickets|helpdesk|"
    r"categor(?:y|ies)|subcategor(?:y|ies))\b",
    re.IGNORECASE,
)
_MODULE_HOLIDAY = re.compile(
    r"\b(holiday|holidays|festival|diwali|christmas|eid)\b",
    re.IGNORECASE,
)
_MODULE_OVERTIME = re.compile(
    r"\b(over\s*time|overtime|ot\b|extra\s+hours?)\b",
    re.IGNORECASE,
)
_MODULE_ATTENDANCE = re.compile(
    r"\b(attendance|attendances|clock[\s-]?in|clock[\s-]?out|check[\s-]?in|"
    r"check[\s-]?out|punch|regulariz(?:e|ation)|late\s+arrival|late\s+in|"
    r"early\s+(?:leave|out)|missed\s+check[\s-]?in|missed\s+check[\s-]?out|"
    r"start\s+break|end\s+break|attendance\s+criteria|attendance\s+analytics|"
    r"forgot\s+to\s+clock[\s-]?out|add\s+attendance)\b",
    re.IGNORECASE,
)
_MODULE_DEVICE = re.compile(
    r"\b(devices?|device\s*stock|device\s*(?:and\s*|&\s*)?hardware|"
    r"allocated\s+devices?|hardware\s+inventory|"
    r"non[\s-]?functional|change\s+status|"
    r"arcbizz\s*(?:no\.?|number|#)?)\b",
    re.IGNORECASE,
)
# Dashboard home — ONLY when the user says "dashboard" (no card-name sticky).
_MODULE_DASHBOARD = re.compile(
    r"\b(?:dashboard|dash\s*board|my\s+dashboard|home\s+dashboard)\b",
    re.IGNORECASE,
)
# HR Hub — Documents + Employee of Month + Fun Activity (not Help Hub / support).
_MODULE_HR_HUB = re.compile(
    r"\b("
    r"hr\s*hub|"
    r"company[\s-]?(?:registry[\s-]?)?documents?|"
    r"admin[\s-]?documents?|"
    r"(?:add|create|apply|edit|update|delete|list|show|view|manage)\s+"
    r"(?:an?\s+|the\s+|new\s+)?(?:company\s+)?documents?|"
    r"old\s+documents?|"
    r"documents?\s+(?:page|module|list|tab)|"
    r"documents|"
    r"employee\s+of\s+(?:the\s+)?month|"
    r"eom|"
    r"no\s+winner|"
    r"employee\s+awarded|"
    r"(?:add|create|apply|edit|update|delete|list|show|view)\s+"
    r"(?:an?\s+|the\s+|new\s+)?eom\s+records?|"
    r"fun\s+activit(?:y|ies)|"
    r"(?:add|create|apply|edit|update|delete|list|show|view)\s+"
    r"(?:an?\s+|the\s+|new\s+)?(?:fun\s+)?activit(?:y|ies)|"
    r"message\s+formats?|"
    r"(?:add|create|apply|edit|update|delete|list|show|view)\s+"
    r"(?:an?\s+|the\s+|new\s+)?(?:message\s+formats?|messages?)|"
    r"vehicle\s+cards?|"
    r"(?:add|create|apply|edit|update|delete|list|show|view)\s+"
    r"(?:an?\s+|the\s+|new\s+)?(?:(?:car|bike|vehicle)\s+)?cards?|"
    r"upcoming\s+birthdays?|"
    r"(?:show|list|view|get|see)\s+(?:(?:me|my|all|the|upcoming)\s+)*birthdays?\b"
    r")\b",
    re.IGNORECASE,
)
# Clear switch to attendance while sticky support is active.
# Bare "Attendance" / "Clock-in problem" are live support category titles — stay on support.
_MODULE_ATTENDANCE_SWITCH = re.compile(
    r"\b(?:(?:show|list|view|see|get)\s+(?:my\s+)?attendance|"
    r"my\s+attendance|today'?s?\s+attendance|mark\s+attendance|"
    r"clock\s*in|clock\s*out|check\s*in|check\s*out|"
    r"regulariz(?:e|ation)|attendance\s+(?:log|criteria|analytics)|"
    r"add\s+attendance|start\s+break|end\s+break|"
    r"forgot\s+to\s+clock)\b",
    re.IGNORECASE,
)
_MODULE_LEAVE = re.compile(
    r"\b(leave|leaves|sl\b|cl\b|pl\b|half[\s-]?day|full[\s-]?day|hourly|"
    r"approve|reject|cancel\s+leave|apply\s+leave|my\s+leave)\b",
    re.IGNORECASE,
)
# Clear leave-module intents only (not bare "Leave" category/subcategory titles).
_MODULE_LEAVE_INTENT = re.compile(
    r"\b(apply\s+leaves?|my\s+leaves?|cancel\s+leaves?|"
    r"approve\s+leaves?|reject\s+leaves?|"
    r"half[\s-]?day|full[\s-]?day|hourly)\b",
    re.IGNORECASE,
)


def _resolve_agent_module(message: str, session: dict) -> str:
    """Tag DB row with leave|holiday|support|overtime|attendance|device|hr_hub|dashboard (sticky on short/yes)."""
    text = (message or "").strip()
    sticky = str(session.get("agent_module") or "").strip().lower()
    if sticky not in (
        "leave",
        "holiday",
        "support",
        "overtime",
        "attendance",
        "device",
        "hr_hub",
        "dashboard",
    ):
        sticky = ""

    # Active leave apply follow-ups stay on leave — but a leave draft must not
    # steal support/holiday/overtime/attendance/device/hr_hub/dashboard (e.g. early leave / Leave category).
    leave_req = session.get("leave_request") or {}
    leave_active = isinstance(leave_req, dict) and bool(leave_req.get("active"))
    if leave_active:
        if sticky in (
            "support",
            "holiday",
            "overtime",
            "attendance",
            "device",
            "hr_hub",
            "dashboard",
        ):
            if _MODULE_LEAVE_INTENT.search(text) or is_leave_list_request(text):
                return "leave"
            # Fall through: keep resolving; sticky non-leave wins for yes/fields.
        else:
            return "leave"

    # Confirmations / very short replies keep the current module.
    if is_confirmation_message(text) or len(text) <= 2:
        return sticky or "leave"

    # Explicit dashboard word → Dashboard (before holiday/birthdays/support steal).
    # No sticky card follow-ups: without "dashboard", birthdays/holidays/leaves use
    # their dedicated modules so Leave/HR Hub keep working in the same chat.
    if _MODULE_DASHBOARD.search(text):
        return "dashboard"

    if _MODULE_SUPPORT.search(text):
        return "support"
    if _MODULE_HOLIDAY.search(text):
        # "Festival" is a Fun Activity Day value. Do not open Holiday while
        # the chat is already on HR Hub unless the user said holiday.
        if sticky == "hr_hub" and not re.search(r"\bholidays?\b", text, re.IGNORECASE):
            return "hr_hub"
        return "holiday"
    if _MODULE_OVERTIME.search(text):
        return "overtime"
    if _MODULE_DEVICE.search(text):
        return "device"
    if _MODULE_HR_HUB.search(text):
        return "hr_hub"

    # Sticky support BEFORE attendance/leave keyword steal.
    # Live category titles may be "Leave", "Attendance", "Clock-in problem" —
    # those are support fields, not a module switch.
    if sticky == "support":
        if _MODULE_LEAVE_INTENT.search(text) or is_leave_list_request(text):
            return "leave"
        if _MODULE_ATTENDANCE_SWITCH.search(text):
            return "attendance"
        return "support"

    # Attendance before leave so "early leave" / clock phrases stay on attendance.
    if _MODULE_ATTENDANCE.search(text):
        return "attendance"

    # Sticky attendance: "leave" in early-leave / reason text must not steal module.
    if sticky == "attendance":
        if _MODULE_LEAVE_INTENT.search(text) or is_leave_list_request(text):
            return "leave"
        return "attendance"

    # Sticky device: keep device unless a clear leave intent.
    if sticky == "device":
        if _MODULE_LEAVE_INTENT.search(text) or is_leave_list_request(text):
            return "leave"
        return "device"

    # Sticky HR Hub (all HR Hub pages including Upcoming Birthdays).
    if sticky == "hr_hub":
        if _MODULE_LEAVE_INTENT.search(text) or is_leave_list_request(text):
            return "leave"
        return "hr_hub"

    if _MODULE_LEAVE.search(text) or is_leave_list_request(text):
        return "leave"

    return sticky or "leave"


def _collapse_duplicate_reply(text: str) -> str:
    """Collapse accidental doubled assistant replies into one copy."""
    text = (text or "").strip()
    if not text:
        return text

    paragraphs = [part.strip() for part in re.split(r"\n\s*\n", text) if part.strip()]
    if len(paragraphs) >= 2:
        collapsed: list[str] = []
        for part in paragraphs:
            if collapsed and collapsed[-1] == part:
                continue
            collapsed.append(part)
        if len(collapsed) < len(paragraphs):
            return "\n\n".join(collapsed)

    length = len(text)
    if length >= 40:
        half = length // 2
        left = text[:half].strip()
        right = text[half:].strip()
        if left and left == right:
            return left
        # Odd-length duplicate with a single newline join.
        if "\n" in text:
            mid = text.find("\n", half - 5)
            if mid > 0:
                left = text[:mid].strip()
                right = text[mid:].strip()
                if left and left == right:
                    return left
    return text


def _reply_text(messages) -> str:
    for message in reversed(messages):
        if message.__class__.__name__ != "AIMessage":
            continue
        content = getattr(message, "content", "")
        if isinstance(content, str) and content.strip():
            return _collapse_duplicate_reply(content)
        if isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, str):
                    parts.append(block)
                elif isinstance(block, dict) and block.get("text"):
                    parts.append(block["text"])
            text = "\n".join(part for part in parts if part).strip()
            if text:
                return _collapse_duplicate_reply(text)
    return "I could not generate a reply."


def _trim_messages_for_agent(messages: list, max_messages: int) -> list:
    """Send only a recent message window to the model (token control)."""
    if max_messages <= 0 or len(messages) <= max_messages:
        return list(messages)

    trimmed = list(messages[-max_messages:])
    # Do not start mid tool-trail; walk back to the Human turn when needed.
    while trimmed and trimmed[0].__class__.__name__ == "ToolMessage":
        start = len(messages) - len(trimmed) - 1
        if start < 0:
            break
        trimmed.insert(0, messages[start])
        if messages[start].__class__.__name__ == "HumanMessage":
            break
    return trimmed


def _cap_session_messages(messages: list, max_messages: int) -> list:
    """Keep session memory bounded after each agent turn."""
    # Keep a bit more in memory than we send to the model.
    keep = max(max_messages * 2, max_messages)
    if keep <= 0 or len(messages) <= keep:
        return list(messages)
    return _trim_messages_for_agent(messages, keep)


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


def _leave_type_catalog(token: str) -> list[dict]:
    try:
        payload = LeaveClient(token).get_leave_types()
    except HrmsApiError:
        return []

    data = payload.get("data") if isinstance(payload, dict) else payload
    if isinstance(data, dict):
        data = data.get("items") or data.get("leaveTypes") or []
    if not isinstance(data, list):
        return []

    catalog = []
    for row in data:
        if not isinstance(row, dict):
            continue
        name = row.get("leave_name") or row.get("name") or ""
        type_id = row.get("_id") or row.get("id") or ""
        if name and type_id:
            catalog.append({"id": str(type_id), "name": str(name)})
    return catalog


def _type_list_reply(catalog: list[dict]) -> str:
    if not catalog:
        return (
            "I could not load leave types from HRMS right now. "
            "Please try again in a moment."
        )
    lines = ["Please choose a leave type from this list:"]
    for index, item in enumerate(catalog, start=1):
        lines.append(f"{index}. {item['name']}")
    lines.append("Reply with the leave type name.")
    return "\n".join(lines)


def _half_note(token: str, request: dict, message: str) -> str:
    duration = str(request.get("leave_time_duration") or "").strip()
    if duration not in ("first_half", "second_half"):
        duration = match_half_choice(message)
    if duration not in ("first_half", "second_half"):
        return ""
    return half_clock_note(token, duration)


def _full_day_text(session: dict, message: str) -> str:
    text = (message or "").strip()
    if not _YES.fullmatch(text):
        return text
    for item in reversed(session.get("messages") or []):
        if item.__class__.__name__ != "HumanMessage":
            continue
        content = _message_text(item)
        if not content or content == text or _YES.fullmatch(content):
            continue
        return content
    return text


def _shift_note(token: str, request: dict, session: dict, message: str) -> str:
    half_note = _half_note(token, request, message)
    if half_note or request.get("needs_half"):
        return half_note
    text = _full_day_text(session, message)
    if _HOURLY.search(text) or not _FULL_DAY.search(text):
        return ""
    return full_clock_note(token)


def _reason_note(request: dict) -> str:
    """Tell the model which apply draft fields are already locked."""
    if not request.get("active"):
        return ""
    parts = []
    duration = str(request.get("leave_time_duration") or "").strip()
    if duration in ("first_half", "second_half"):
        label = "first half" if duration == "first_half" else "second half"
        parts.append(
            f"Half already chosen for this request: {label}. "
            "Do not ask which half again. Confirm with that half and on yes call apply_leave."
        )
    elif duration == "hourly":
        parts.append(
            "Duration is hourly for this request. Do not change it to full day or half day."
        )
    elif duration == "full_day":
        parts.append("Duration is full day for this request.")
    type_name = " ".join(str(request.get("leave_type_name") or "").split())
    if type_name:
        parts.append(
            f"Leave type already chosen: {type_name}. Do not ask for leave type again."
        )
    reason = " ".join(str(request.get("reason") or "").split())
    if reason:
        parts.append(
            "The leave reason for this request is already stored: "
            f"{reason}. Do not ask for the reason again. "
            "Use this exact reason in the confirmation and in apply_leave."
        )
    return " ".join(parts)


def _tools_for_module(module: str, token: str, user_id: str, session: dict) -> list:
    """Bind only the active module's tools (token control; behavior unchanged per module)."""
    name = (module or "leave").strip().lower()
    if name == "holiday":
        return build_holiday_tools(token, session)
    if name == "support":
        return build_support_tools(token, session)
    if name == "overtime":
        return build_overtime_tools(token, user_id, session)
    if name == "attendance":
        return build_attendance_tools(token, user_id, session)
    if name == "device":
        return build_device_tools(token, session)
    if name == "dashboard":
        return build_dashboard_tools(token, user_id, session)
    if name == "hr_hub":
        # Additive: full HR Hub pages including Upcoming Birthdays.
        return (
            build_hr_hub_documents_tools(token, session)
            + build_hr_hub_employee_of_month_tools(token, session)
            + build_hr_hub_fun_activity_tools(token, session)
            + build_hr_hub_message_format_tools(token, session)
            + build_hr_hub_vehicle_cards_tools(token, session)
            + build_hr_hub_upcoming_birthdays_tools(token, session)
        )
    return build_leave_tools(token, user_id, session)


def _run_agent(
    token: str,
    user_id: str,
    session: dict,
    messages: list,
    half_note: str = "",
    reason_note: str = "",
    agent_module: str | None = None,
):
    model = ChatOpenAI(
        model=settings.OPENAI_MODEL,
        api_key=settings.OPENAI_API_KEY,
        temperature=0,
    )
    module = (agent_module or session.get("agent_module") or "leave")
    module = str(module).strip().lower()
    if module not in (
        "leave",
        "holiday",
        "support",
        "overtime",
        "attendance",
        "device",
        "hr_hub",
        "dashboard",
    ):
        module = "leave"
    tools = _tools_for_module(module, token, user_id, session)
    # Half-day clock note is leave-only. reason_note is used by leave/support/hr_hub/dashboard.
    prompt_half = half_note if module == "leave" else ""
    prompt_reason = reason_note if module in (
        "leave",
        "support",
        "hr_hub",
        "dashboard",
    ) else ""
    agent = create_react_agent(
        model,
        tools,
        prompt=build_leave_prompt(
            date.today().isoformat(),
            prompt_half,
            prompt_reason,
            access=session.get("access"),
            access_loaded=bool(session.get("access_loaded")),
            role_key=session.get("role_key"),
            agent_module=module,
        ),
    )
    return agent.invoke({"messages": messages})


def _role_info(token: str, session: dict) -> tuple[str | None, str | None]:
    """Cache HRMS role + access; do not break chat if session API fails."""
    if (
        "role_key" in session
        and "role_id" in session
        and "access" in session
        and "access_loaded" in session
    ):
        return session.get("role_key"), session.get("role_id")

    role_key = None
    role_id = None
    access: dict = {}
    access_loaded = False
    try:
        payload = LeaveClient(token).get_user_session()
        data = payload.get("data") if isinstance(payload, dict) else None
        if isinstance(data, dict):
            access_loaded = True
            if data.get("roleKey") is not None:
                role_key = str(data.get("roleKey"))
            if data.get("roleId") is not None:
                role_id = str(data.get("roleId"))
            raw_access = data.get("access")
            access = raw_access if isinstance(raw_access, dict) else {}
    except HrmsApiError:
        pass

    session["role_key"] = role_key
    session["role_id"] = role_id
    session["access"] = access
    session["access_loaded"] = access_loaded
    return role_key, role_id


def _usage_from_messages(messages) -> tuple[int | None, int | None, int | None]:
    """Sum token usage from AIMessage metadata (model calls only)."""
    input_tokens = 0
    output_tokens = 0
    total_tokens = 0
    found = False

    for message in messages or []:
        if message.__class__.__name__ != "AIMessage":
            continue

        usage = getattr(message, "usage_metadata", None) or {}
        if not usage:
            meta = getattr(message, "response_metadata", None) or {}
            usage = meta.get("token_usage") or meta.get("usage") or {}
        if not isinstance(usage, dict) or not usage:
            continue

        inp = usage.get("input_tokens", usage.get("prompt_tokens"))
        out = usage.get("output_tokens", usage.get("completion_tokens"))
        tot = usage.get("total_tokens")
        if inp is None and out is None and tot is None:
            continue

        found = True
        inp_i = int(inp or 0)
        out_i = int(out or 0)
        input_tokens += inp_i
        output_tokens += out_i
        total_tokens += int(tot) if tot is not None else (inp_i + out_i)

    if not found:
        return None, None, None
    return input_tokens, output_tokens, total_tokens


def _persist(
    session_id: str,
    user_id: str,
    input_mode: str,
    role: str,
    content: str,
    role_key: str | None = None,
    role_id: str | None = None,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    total_tokens: int | None = None,
    agent_module: str | None = None,
) -> None:
    save_chat_message(
        agent_key=AGENT_KEY_HRMS,
        agent_module=agent_module,
        session_id=session_id,
        user_id=user_id,
        input_mode=input_mode,
        role=role,
        content=content,
        role_key=role_key,
        role_id=role_id,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=total_tokens,
    )


def run_leave_chat(
    session_id: str,
    user_id: str,
    token: str,
    message: str,
    input_mode: str = "chat",
) -> str:
    assert_session_owner(session_id, user_id)
    session = get_session(session_id, user_id)

    history_max = max(int(getattr(settings, "AGENT_HISTORY_MAX_MESSAGES", 20) or 20), 4)

    # Restart ke baad memory empty ho to DB se recent history lao (not full table).
    if not session.get("messages"):
        session["messages"] = load_chat_messages(
            agent_key=AGENT_KEY_HRMS,
            session_id=session_id,
            user_id=user_id,
            limit=history_max * 2,
        )

    role_key, role_id = _role_info(token, session)
    access = session.get("access") or {}
    access_loaded = bool(session.get("access_loaded"))

    catalog = _leave_type_catalog(token)
    request = note_user_message(session, message, catalog)

    # Write tools (apply/update/cancel/delete/approve) only on a clear yes this turn.
    session["allow_write"] = is_confirmation_message(message)

    agent_module = _resolve_agent_module(message, session)
    session["agent_module"] = agent_module

    # Leave apply draft is leave-module only. Clear it on support/holiday/OT so
    # type/reason gates and apply_leave cannot steal another module's turn.
    if agent_module != "leave" and request.get("active"):
        clear_leave_request(session)
        request = session["leave_request"]

    session["messages"].append(HumanMessage(content=message))
    _persist(
        session_id,
        user_id,
        input_mode,
        "human",
        message,
        role_key=role_key,
        role_id=role_id,
        agent_module=agent_module,
    )

    # Leave apply gates only while on the leave module (existing leave behavior).
    if agent_module == "leave":
        can_own_apply = can_access(access, "employeeLeave", "createLeaveRequest")
        can_admin_apply = can_access(access, "adminLeave", "createLeavePolicy")

        # Admin Add Leave path (for other OR self via employee dropdown) — no own type gates.
        if is_apply_leave_for_other_request(message):
            clear_leave_request(session)
            request = session["leave_request"]
        # Role has Admin Add Leave but not employee self-apply: bare "apply leave"
        # must use search_employees_for_leave + admin_apply_leave (UI includes self).
        elif (
            access_loaded
            and request.get("active")
            and can_admin_apply
            and not can_own_apply
        ):
            clear_leave_request(session)
            request = session["leave_request"]

        # Deny only when neither own apply nor admin Add Leave is allowed.
        if (
            access_loaded
            and request.get("active")
            and not can_own_apply
            and not can_admin_apply
        ):
            clear_leave_request(session)
            reply = "You do not have permission to apply leave."
            session["messages"].append(AIMessage(content=reply))
            _persist(
                session_id,
                user_id,
                input_mode,
                "ai",
                reply,
                role_key=role_key,
                role_id=role_id,
                agent_module=session.get("agent_module"),
            )
            return reply

        # Half day with no chosen half → ask before type, reason, or the model.
        if request.get("active") and request.get("needs_half") and not request.get("leave_time_duration"):
            reply = "Please choose first half or second half."
            session["messages"].append(AIMessage(content=reply))
            _persist(
                session_id,
                user_id,
                input_mode,
                "ai",
                reply,
                role_key=role_key,
                role_id=role_id,
                agent_module=session.get("agent_module"),
            )
            return reply

        # Leave-type list only for an active APPLY with missing type.
        # Cancel / update / list never reach here because state clears that gate.
        if request.get("active") and not request.get("leave_type_id"):
            reply = _type_list_reply(catalog)
            session["messages"].append(AIMessage(content=reply))
            _persist(
                session_id,
                user_id,
                input_mode,
                "ai",
                reply,
                role_key=role_key,
                role_id=role_id,
                agent_module=session.get("agent_module"),
            )
            return reply

        # Type present, reason missing → ask only for reason. No confirmation yet.
        if request.get("active") and not request.get("reason"):
            reply = (
                f"Leave type set to {request.get('leave_type_name')}. "
                "Please share the leave reason."
            )
            session["messages"].append(AIMessage(content=reply))
            _persist(
                session_id,
                user_id,
                input_mode,
                "ai",
                reply,
                role_key=role_key,
                role_id=role_id,
                agent_module=session.get("agent_module"),
            )
            return reply

        # Type + reason set, but user never named a leave date / today → ask date.
        # Never invent or default to today.
        if (
            request.get("active")
            and request.get("leave_type_id")
            and request.get("reason")
            and not request.get("has_leave_date")
        ):
            reply = (
                "Please provide the leave date "
                "(for example today, tomorrow, or 15/12/2026). "
                "I will not assume today's date."
            )
            session["messages"].append(AIMessage(content=reply))
            _persist(
                session_id,
                user_id,
                input_mode,
                "ai",
                reply,
                role_key=role_key,
                role_id=role_id,
                agent_module=session.get("agent_module"),
            )
            return reply

    hr_hub_note = ""
    if agent_module == "hr_hub":
        doc_early, doc_note = prepare_hr_hub_document_add(session, message)
        eom_early, eom_note = prepare_hr_hub_eom_add(session, message)
        fa_early, fa_note = prepare_hr_hub_fun_activity_add(session, message)
        mf_early, mf_note = prepare_hr_hub_message_format_add(session, message)
        vc_early, vc_note = prepare_hr_hub_vehicle_card_add(session, message)
        ub_early, ub_note = prepare_hr_hub_upcoming_birthdays(session, message)
        hr_hub_early = doc_early or eom_early or fa_early or mf_early or vc_early or ub_early
        hr_hub_note = "\n".join(
            part
            for part in (doc_note, eom_note, fa_note, mf_note, vc_note, ub_note)
            if part
        ).strip()
        if hr_hub_early:
            session["messages"].append(AIMessage(content=hr_hub_early))
            _persist(
                session_id,
                user_id,
                input_mode,
                "ai",
                hr_hub_early,
                role_key=role_key,
                role_id=role_id,
                agent_module=session.get("agent_module"),
            )
            return hr_hub_early

    dashboard_note = ""
    if agent_module == "dashboard":
        dash_early, dashboard_note = prepare_dashboard(session, message)
        if dash_early:
            session["messages"].append(AIMessage(content=dash_early))
            _persist(
                session_id,
                user_id,
                input_mode,
                "ai",
                dash_early,
                role_key=role_key,
                role_id=role_id,
                agent_module=session.get("agent_module"),
            )
            return dash_early

    half_note = _shift_note(token, request, session, message) if agent_module == "leave" else ""
    if agent_module == "leave":
        reason_note = _reason_note(request)
    elif agent_module == "support":
        # Same-turn priority reuse note; never invent; no cross-ticket reuse.
        reason_note = support_priority_prompt_note(session)
    elif agent_module == "hr_hub":
        reason_note = hr_hub_note
    elif agent_module == "dashboard":
        reason_note = dashboard_note
    else:
        reason_note = ""

    # List from a fresh HRMS call. Do not send older chat rows to the model.
    if is_leave_list_request(message):
        can_view_own = can_access(access, "employeeLeave", "viewOwnLeave")
        can_view_requests = can_access(access, "adminLeave", "viewLeaveRequests")
        if access_loaded and not can_view_own and not can_view_requests:
            reply = "You do not have permission to view leaves."
            session["messages"].append(AIMessage(content=reply))
            _persist(
                session_id,
                user_id,
                input_mode,
                "ai",
                reply,
                role_key=role_key,
                role_id=role_id,
                agent_module=session.get("agent_module"),
            )
            return reply
        # "Show my leaves" without viewOwnLeave must NOT dump team list as "your" leaves.
        if (
            access_loaded
            and is_my_own_leave_list_request(message)
            and not can_view_own
        ):
            if can_view_requests:
                reply = (
                    "You do not have permission to view your own leave list. "
                    "You can ask for pending or all team leave requests instead."
                )
            else:
                reply = "You do not have permission to view your own leaves."
            session["messages"].append(AIMessage(content=reply))
            _persist(
                session_id,
                user_id,
                input_mode,
                "ai",
                reply,
                role_key=role_key,
                role_id=role_id,
                agent_module=session.get("agent_module"),
            )
            return reply
        result = _run_agent(
            token,
            user_id,
            session,
            [HumanMessage(content=message)],
            half_note,
            reason_note,
            agent_module=session.get("agent_module") or "leave",
        )
        result_messages = result.get("messages") or []
        # Fresh list call only (no old rows to the model), but keep tool trail
        # in session so later approve/cancel/update can use real leave _id.
        for index, item in enumerate(result_messages):
            if index == 0 and item.__class__.__name__ == "HumanMessage":
                continue
            session["messages"].append(item)
        session["messages"] = _cap_session_messages(session["messages"], history_max)
        reply = _reply_text(result_messages)
        in_tok, out_tok, tot_tok = _usage_from_messages(result_messages)
        _persist(
            session_id,
            user_id,
            input_mode,
            "ai",
            reply,
            role_key=role_key,
            role_id=role_id,
            input_tokens=in_tok,
            output_tokens=out_tok,
            total_tokens=tot_tok,
            agent_module=session.get("agent_module"),
        )
        return reply

    agent_messages = _trim_messages_for_agent(session["messages"], history_max)
    result = _run_agent(
        token,
        user_id,
        session,
        agent_messages,
        half_note,
        reason_note,
        agent_module=session.get("agent_module") or "leave",
    )
    # Merge: keep pre-window session prefix + new agent result suffix.
    if len(session["messages"]) > len(agent_messages):
        prefix = session["messages"][: len(session["messages"]) - len(agent_messages)]
        session["messages"] = prefix + list(result["messages"])
    else:
        session["messages"] = list(result["messages"])
    session["messages"] = _cap_session_messages(session["messages"], history_max)
    reply = _reply_text(result["messages"])
    in_tok, out_tok, tot_tok = _usage_from_messages(result["messages"])
    _persist(
        session_id,
        user_id,
        input_mode,
        "ai",
        reply,
        role_key=role_key,
        role_id=role_id,
        input_tokens=in_tok,
        output_tokens=out_tok,
        total_tokens=tot_tok,
        agent_module=session.get("agent_module"),
    )
    return reply