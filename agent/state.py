import re

_sessions: dict[str, dict] = {}

_MONTH = (
    r"(?:january|february|march|april|may|june|july|august|september|"
    r"october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)"
)

# Cancel / update / list / approve / reject must not open the apply type gate.
_NON_APPLY = re.compile(
    r"\b(?:cancel|update|edit|delete|remove|approve|reject|show|list|previous|my\s+leaves)\b",
    re.IGNORECASE,
)

# Other HRMS modules (support / holiday / …) must not open the leave-apply type gate.
# Keep this intent-based so "apply" + support/ticket does not ask for leave types.
_OTHER_MODULE = re.compile(
    r"(?i)(?:"
    r"\bsupport(?:\s+tickets?)?\b|"
    r"\bholidays?\b|"
    r"\battendance\b|"
    r"\bpayroll\b|"
    r"\bovertime\b|"
    r"\bdashboard\b|"
    r"\bhr\s*hub\b|"
    r"\b(?:company\s+)?documents?\b|"
    r"\bemployee\s+of\s+(?:the\s+)?month\b|"
    r"\beom\b|"
    r"\bno\s+winner\b|"
    r"\bfun\s+activit(?:y|ies)\b|"
    r"\bmessage\s+formats?\b|"
    r"\bvehicle\s+cards?\b|"
    r"\bupcoming\s+birthdays?\b|"
    r"\b(?:create|raise|open|new)\s+tickets?\b|"
    r"\btickets?\b.{0,30}\b(?:create|raise|open|apply|list|show|my)\b|"
    r"\b(?:create|raise|open|apply|list|show|my)\b.{0,30}\btickets?\b"
    r")"
)

_APPLY_WORDS = re.compile(
    r"\b(?:apply|half[\s-]?day|full[\s-]?day|first\s+half|second\s+half|hourly)\b",
    re.IGNORECASE,
)
_HOURLY = re.compile(r"\bhourly\b", re.IGNORECASE)
_REASON_MARK = re.compile(
    r"(?is)\breasons?\s*(?:is|:|=|-)\s*(.+)$",
)

_LEAVE_WORD = re.compile(r"\bleave\b", re.IGNORECASE)

_FIRST_HALF = re.compile(r"\b(?:first|1st)\s+half\b", re.IGNORECASE)
_SECOND_HALF = re.compile(r"\b(?:second|2nd)\s+half\b", re.IGNORECASE)
_HALF_DAY = re.compile(r"\bhalf[\s-]?day\b", re.IGNORECASE)

# A spoken reason must still pass the same minimum enforced inside apply_leave.
_REASON_MIN = 10

_CONFIRMATION = re.compile(
    r"^(?:yes|yeah|yep|ok|okay|confirm|confirmed|sure|haan|ha)"
    r"(?:\s*[,!.]*)"
    r"(?:\s+(?:it\s+is\s+)?(?:confirmed|confirm|correct|right|please|go\s+ahead|do\s+it))*"
    r"\s*[.!?]*$",
    re.IGNORECASE,
)


def is_confirmation_message(text: str) -> bool:
    """True when the user is clearly confirming a pending leave write."""
    return bool(_CONFIRMATION.match((text or "").strip()))

_CLOCK_ONLY = re.compile(
    r"^(?:from\s+)?\d{1,2}(?::\d{2})?(?:\s*(?:am|pm))?"
    r"\s*(?:to|-)\s*"
    r"\d{1,2}(?::\d{2})?(?:\s*(?:am|pm))?"
    r"(?:\s*(?:hours?|hrs?))?$",
    re.IGNORECASE,
)

_FILLER = re.compile(
    r"\b(?:for|a|an|the|please|i|want|need|me|my|on|to|of|day|leave|from|today|tomorrow|yesterday)\b",
    re.IGNORECASE,
)


def empty_leave_request() -> dict:
    return {
        "active": False,
        "awaiting": "",
        "leave_type_id": "",
        "leave_type_name": "",
        "reason": "",
        "needs_half": False,
        "leave_time_duration": "",
        "has_leave_date": False,
    }


def get_session(session_id: str, user_id: str) -> dict:
    current = _sessions.get(session_id)
    if current and current["user_id"] != user_id:
        raise PermissionError("This session_id belongs to another user")
    if current is None:
        current = {
            "user_id": user_id,
            "messages": [],
            "leave_request": empty_leave_request(),
        }
        _sessions[session_id] = current
    current.setdefault("leave_request", empty_leave_request())
    return current


def clear_leave_request(session: dict) -> None:
    session["leave_request"] = empty_leave_request()


def match_half_choice(text: str) -> str:
    """Return first_half or second_half only when the user named that half."""
    if _FIRST_HALF.search(text or ""):
        return "first_half"
    if _SECOND_HALF.search(text or ""):
        return "second_half"
    return ""


def _mentions_half_day(text: str) -> bool:
    """True for half-day / first-second half / 'half leave' (not hourly)."""
    if match_half_choice(text) or _HALF_DAY.search(text or ""):
        return True
    # "Apply half leave" has no "half day" / first|second half yet
    if _HOURLY.search(text or ""):
        return False
    return bool(re.search(r"\bhalf\b", text or "", flags=re.IGNORECASE))


def _contains_date(text: str) -> bool:
    lowered = text.lower()
    if re.search(rf"\b\d{{1,2}}(?:st|nd|rd|th)?\b[\s,/-]*{_MONTH}\b", lowered):
        return True
    if re.search(rf"\b{_MONTH}\b[\s,/-]*\d{{1,2}}(?:st|nd|rd|th)?\b", lowered):
        return True
    if re.search(r"\b\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?\b", lowered):
        return True
    if re.search(r"\b\d{4}-\d{2}-\d{2}\b", lowered):
        return True
    return False


_TODAY_RELATIVE = re.compile(
    r"\b(?:today|tomorrow|yesterday|aaj|kal)\b",
    re.IGNORECASE,
)


def user_stated_leave_date(text: str) -> bool:
    """True when the user named a leave day (calendar date or today/tomorrow).

    Clock times alone (e.g. 9 to 11) are not a leave date.
    """
    t = text or ""
    if _TODAY_RELATIVE.search(t):
        return True
    return _contains_date(t)


def _is_non_apply_intent(text: str) -> bool:
    return bool(_NON_APPLY.search(text))


def _is_other_module_intent(text: str) -> bool:
    """True for support/holiday/other modules — not leave apply."""
    return bool(_OTHER_MODULE.search(text or ""))


# Tight leave-list intent only. Do not use verb.*leave — that false-matches
# support subjects like "cannot see today leave balance".
_LIST_LEAVES = re.compile(
    r"(?:"
    r"\b(?:show|list|see|view|previous)\s+(?:(?:all|the|my|previous)\s+)*leaves?\b|"
    r"\bmy\s+leaves?\b|"
    r"\bleaves?\b\s+(?:to\s+)?(?:show|list|see|view)\b"
    r")",
    re.IGNORECASE,
)
_NOT_LIST = re.compile(
    r"\b(?:apply|cancel|update|edit|delete|remove|approve|reject)\b",
    re.IGNORECASE,
)


def is_leave_list_request(text: str) -> bool:
    """True when the user is asking to see leaves, not to apply or cancel."""
    if _NOT_LIST.search(text or ""):
        return False
    return bool(_LIST_LEAVES.search(text or ""))


def is_my_own_leave_list_request(text: str) -> bool:
    """True for 'my/own leaves' — must use list_my_leaves, never team list as 'yours'."""
    if not is_leave_list_request(text):
        return False
    return bool(
        re.search(r"(?i)\b(?:my|own)\s+leaves?\b|\bleaves?\s+(?:of\s+)?mine\b", text or "")
    )

def is_apply_leave_for_other_request(text: str) -> bool:
    """True when admin/other-employee leave apply — not own apply_leave draft gates."""
    t = text or ""
    if not _LEAVE_WORD.search(t):
        return False
    return bool(
        re.search(
            r"(?i)\b(?:for\s+(?:another|other)\s+(?:employee|person|user)|"
            r"for\s+someone\s+else|on\s+behalf)\b",
            t,
        )
    )


def _looks_like_new_leave(text: str, leave_types: list[dict] | None = None) -> bool:
    """Start apply slots only for apply. Never for cancel / update / list."""
    if _is_non_apply_intent(text):
        return False
    # "apply support ticket" / holiday / other modules → model + that module's tools.
    if _is_other_module_intent(text):
        return False
    # Admin apply-for-other uses search_employees_for_leave + admin_apply_leave;
    # do not open the own-apply type/reason gate (that would ask type before list).
    if is_apply_leave_for_other_request(text):
        return False
    # "apply / half / full / hourly leave" even without a date yet — track type/reason
    # so the first yes can apply without a leave-type miss loop.
    if _APPLY_WORDS.search(text):
        return True
    if not _contains_date(text):
        return False
    # "Family Function leave on 26/11" (no apply words) is leave selection / clarify,
    # not a new apply — otherwise update/approve "which one?" answers open apply gate.
    if leave_types and match_leave_type(text, leave_types):
        return False
    # "leave for 15 november" is apply only when cancel/update words are absent.
    return bool(_LEAVE_WORD.search(text))


def _type_labels(name: str) -> list[str]:
    full = (name or "").strip()
    if not full:
        return []
    labels = [full]
    short = full.split("(", 1)[0].strip()
    if short and short.casefold() != full.casefold() and len(short) >= 3:
        labels.append(short)
    return labels


def match_leave_type(text: str, leave_types: list[dict]) -> dict | None:
    """Match only an explicit leave-type name from the live API list."""
    best = None
    best_len = 0
    for item in leave_types:
        for label in _type_labels(str(item.get("name") or "")):
            if len(label) < 3:
                continue
            if re.search(rf"\b{re.escape(label)}\b", text, flags=re.IGNORECASE):
                if len(label) > best_len:
                    best = item
                    best_len = len(label)
    return best


def _set_type(request: dict, item: dict) -> dict:
    request["leave_type_id"] = str(item["id"])
    request["leave_type_name"] = str(item["name"])
    return request


def _set_awaiting(request: dict) -> None:
    if not request["active"]:
        request["awaiting"] = ""
        return
    if request.get("needs_half") and not request.get("leave_time_duration"):
        request["awaiting"] = "half"
    elif not request["leave_type_id"]:
        request["awaiting"] = "type"
    elif not request["reason"]:
        request["awaiting"] = "reason"
    elif not request.get("has_leave_date"):
        request["awaiting"] = "date"
    else:
        request["awaiting"] = ""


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


def _leftover_words(text: str) -> str:
    stripped = _APPLY_WORDS.sub(" ", text)
    stripped = _FIRST_HALF.sub(" ", stripped)
    stripped = _SECOND_HALF.sub(" ", stripped)
    stripped = _HALF_DAY.sub(" ", stripped)
    stripped = _LEAVE_WORD.sub(" ", stripped)
    stripped = _FILLER.sub(" ", stripped)
    stripped = re.sub(r"\b\d{1,2}(?:st|nd|rd|th)?\b", " ", stripped, flags=re.IGNORECASE)
    stripped = re.sub(r"\b\d{2,4}\b", " ", stripped)
    stripped = re.sub(_MONTH, " ", stripped, flags=re.IGNORECASE)
    return stripped


def _is_half_only(text: str) -> bool:
    if not _mentions_half_day(text):
        return False
    return not re.search(r"[a-z]{3,}", _leftover_words(text), flags=re.IGNORECASE)


def _is_apply_command(text: str, leave_types: list[dict] | None = None) -> bool:
    """True for the apply request itself, not for a reason sentence."""
    if _looks_like_new_leave(text, leave_types) or _is_half_only(text):
        return True
    if not _APPLY_WORDS.search(text):
        return False
    return not re.search(r"[a-z]{3,}", _leftover_words(text), flags=re.IGNORECASE)


def _is_date_phrase(text: str) -> bool:
    return not re.search(r"[a-z]{3,}", _leftover_words(text), flags=re.IGNORECASE) and bool(
        _contains_date(text) or re.search(rf"\b{_MONTH}\b", text, flags=re.IGNORECASE)
    )


def _is_type_only(text: str, leave_types: list[dict]) -> bool:
    named = match_leave_type(text, leave_types)
    if not named:
        return False
    stripped = text
    for label in _type_labels(str(named.get("name") or "")):
        stripped = re.sub(rf"\b{re.escape(label)}\b", " ", stripped, flags=re.IGNORECASE)
    return not re.search(r"[a-z]{3,}", _FILLER.sub(" ", stripped), flags=re.IGNORECASE)


def _extract_inline_reason(text: str, leave_types: list[dict]) -> str:
    """Pull a reason from the same apply sentence when the user already gave one."""
    marked = _REASON_MARK.search(text or "")
    if marked:
        candidate = " ".join(marked.group(1).strip().strip("\"'").split())
        if len(candidate) >= _REASON_MIN and not _is_type_only(candidate, leave_types):
            return candidate

    stripped = text or ""
    named = match_leave_type(stripped, leave_types)
    if named:
        for label in _type_labels(str(named.get("name") or "")):
            stripped = re.sub(rf"\b{re.escape(label)}\b", " ", stripped, flags=re.IGNORECASE)
    stripped = _APPLY_WORDS.sub(" ", stripped)
    stripped = _FIRST_HALF.sub(" ", stripped)
    stripped = _SECOND_HALF.sub(" ", stripped)
    stripped = _HALF_DAY.sub(" ", stripped)
    stripped = _LEAVE_WORD.sub(" ", stripped)
    stripped = _FILLER.sub(" ", stripped)
    stripped = re.sub(r"(?i)\breasons?\b", " ", stripped)
    stripped = re.sub(r"\b\d{1,2}(?:st|nd|rd|th)?\b", " ", stripped, flags=re.IGNORECASE)
    stripped = re.sub(r"\b\d{2,4}\b", " ", stripped)
    stripped = re.sub(_MONTH, " ", stripped, flags=re.IGNORECASE)
    stripped = re.sub(r"\b\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?\b", " ", stripped)
    leftover = " ".join(stripped.split()).strip(" .,:;-")
    if len(leftover) >= _REASON_MIN and not _is_type_only(leftover, leave_types):
        return leftover
    return ""


def _recover_spoken_reason(session: dict, leave_types: list[dict]) -> str:
    """Keep a reason already said in THIS apply only, before leave type was chosen.

    Stop at a new apply / leave request line so an older leave reason is never reused.
    """
    for message in reversed(session.get("messages") or []):
        if message.__class__.__name__ != "HumanMessage":
            continue
        text = _message_text(message)
        if not text:
            continue
        # New apply / cancel / list boundary first — never skip these as a date phrase.
        if (
            _looks_like_new_leave(text, leave_types)
            or _is_apply_command(text, leave_types)
            or _is_non_apply_intent(text)
        ):
            # Same apply line may already include "reason: ..."
            inline = _extract_inline_reason(text, leave_types)
            if inline:
                return inline
            break
        if (
            _CONFIRMATION.fullmatch(text)
            or _CLOCK_ONLY.fullmatch(text)
            or _is_date_phrase(text)
            or _is_type_only(text, leave_types)
        ):
            continue
        if len(text) < _REASON_MIN:
            continue
        return text
    return ""


def note_user_message(session: dict, message: str, leave_types: list[dict]) -> dict:
    """Track type and reason for the current apply request only.

    Type is set only when the user names a leave type from the live API list.
    Reason text is never used to guess a leave type.
    Cancel / update / list clear the apply gate so those flows reach the model.
    """
    request = session.setdefault("leave_request", empty_leave_request())
    text = (message or "").strip()
    if not text:
        return request

    # Cancel / update / list / show → do not ask for leave type.
    if _is_non_apply_intent(text):
        clear_leave_request(session)
        return session["leave_request"]

    # Support / holiday / other module → clear leave apply gate; let the model run.
    if _is_other_module_intent(text):
        clear_leave_request(session)
        return session["leave_request"]

    # Apply leave for another employee → agent tools (list-first); not own type gate.
    if is_apply_leave_for_other_request(text):
        clear_leave_request(session)
        return session["leave_request"]

    awaiting = request.get("awaiting") or ""

    # Waiting for half MUST run before new-apply detection. Otherwise a bare
    # "first half" / "second half" matches _APPLY_WORDS, clears the draft, and
    # the type list is asked again.
    if request.get("active") and awaiting == "half":
        if is_confirmation_message(text):
            return request
        choice = match_half_choice(text)
        if choice:
            request["leave_time_duration"] = choice
        if user_stated_leave_date(text):
            request["has_leave_date"] = True
        _set_awaiting(request)
        return request

    # Active apply draft + user only answers the half → set half, do not restart.
    # Covers cases where needs_half was not set yet but the model already asked.
    if request.get("active") and _is_half_only(text):
        choice = match_half_choice(text)
        if choice:
            request["needs_half"] = True
            request["leave_time_duration"] = choice
            if user_stated_leave_date(text):
                request["has_leave_date"] = True
            _set_awaiting(request)
            return request

    # New apply → clear old type and reason from this session.
    if _looks_like_new_leave(text, leave_types):
        named = match_leave_type(text, leave_types)
        request.clear()
        request.update(empty_leave_request())
        request["active"] = True
        if named:
            _set_type(request, named)
        if _mentions_half_day(text):
            request["needs_half"] = True
            request["leave_time_duration"] = match_half_choice(text)
        elif _HOURLY.search(text):
            request["leave_time_duration"] = "hourly"
        elif re.search(r"\bfull[\s-]?day\b", text, flags=re.IGNORECASE):
            request["leave_time_duration"] = "full_day"
        inline_reason = _extract_inline_reason(text, leave_types)
        if inline_reason:
            request["reason"] = inline_reason
        if user_stated_leave_date(text):
            request["has_leave_date"] = True
        _set_awaiting(request)
        return request

    if not request.get("active"):
        return request

    # Waiting for leave date (after type + reason): accept today/tomorrow or a calendar date.
    if awaiting == "date":
        if is_confirmation_message(text):
            return request
        if user_stated_leave_date(text):
            request["has_leave_date"] = True
        _set_awaiting(request)
        return request

    # Waiting for type: accept only an explicit API leave-type name.
    if awaiting == "type":
        if is_confirmation_message(text):
            return request
        named = match_leave_type(text, leave_types)
        if named:
            _set_type(request, named)
            if not str(request.get("reason") or "").strip():
                recovered = _recover_spoken_reason(session, leave_types)
                if recovered:
                    request["reason"] = recovered
        if user_stated_leave_date(text):
            request["has_leave_date"] = True
        _set_awaiting(request)
        return request

    # Waiting for reason: store reason only. Do not match leave types here.
    # Never treat a bare "yes" as the leave reason (that caused confirm loops).
    # Bare date / today alone is not a reason — mark has_leave_date and keep waiting.
    if awaiting == "reason":
        if is_confirmation_message(text):
            return request
        if _is_date_phrase(text) or (
            user_stated_leave_date(text)
            and not re.search(r"[a-z]{3,}", _FILLER.sub(" ", text), flags=re.IGNORECASE)
        ):
            request["has_leave_date"] = True
            _set_awaiting(request)
            return request
        request["reason"] = text
        if user_stated_leave_date(text):
            request["has_leave_date"] = True
        _set_awaiting(request)
        return request

    # Active draft with type+reason already set: still catch a late-stated date.
    if user_stated_leave_date(text):
        request["has_leave_date"] = True
        _set_awaiting(request)

    return request