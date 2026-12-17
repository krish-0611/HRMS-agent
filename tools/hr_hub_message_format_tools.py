import json
import re

from langchain_core.tools import tool

from agent.state import is_confirmation_message
from core.permissions import can_access
from tools.hr_hub_message_format_client import HrHubMessageFormatClient
from tools.leave_client import HrmsApiError

_MF_WRITE_INTENT = re.compile(
    r"(?i)\b(?:"
    r"(?:add|create|apply)\s+(?:an?\s+|the\s+|new\s+)?(?:message\s+formats?|messages?)"
    r"|(?:update|edit)\s+(?:an?\s+|the\s+|this\s+)?(?:message\s+formats?|messages?)"
    r"|delete\s+(?:all\s+)?(?:message\s+formats?|messages?)"
    r")\b"
)
_MF_ADD_START = re.compile(
    r"(?i)\b(?:add|create|apply)\s+(?:an?\s+|the\s+|new\s+)?(?:message\s+formats?|messages?)\b"
)
_MF_LIST_INTENT = re.compile(
    r"(?i)\b(?:show|list|view|get)\b.{0,40}\b(?:message\s+formats?|messages?)\b"
)
_PERM_DENY = "You do not have permission to manage Message Format records."
_MF_SESSION_KEYS = (
    "hr_hub_mf_active",
    "hr_hub_mf_step",
    "hr_hub_mf_title",
    "hr_hub_mf_category",
    "hr_hub_mf_content",
)


def _clear_mf_add_state(session: dict) -> None:
    for key in _MF_SESSION_KEYS:
        session.pop(key, None)


def _visible_text_len(value: str) -> int:
    text = re.sub(r"<[^>]*>", " ", str(value or ""))
    text = re.sub(r"(?i)&nbsp;", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return len(text)


def _ask_title() -> str:
    return (
        "Let's start adding the message format.\n\n"
        "First, please provide the **Title** of the message."
    )


def _ask_category() -> str:
    return (
        "Please provide the **Category** "
        "(type a new name, or reuse one from existing message formats)."
    )


def _ask_content() -> str:
    return "Please provide the **Message content**."


def _mf_summary(session: dict) -> str:
    title = session.get("hr_hub_mf_title") or ""
    category = session.get("hr_hub_mf_category") or ""
    content = session.get("hr_hub_mf_content") or ""
    preview = content if len(content) <= 400 else content[:400] + "…"
    return (
        "Please confirm adding this message format with these exact details "
        "(do not invent missing values):\n\n"
        f"- **Title:** {title}\n"
        f"- **Category:** {category}\n"
        f"- **Message content:** {preview}\n\n"
        'Reply with "yes" to proceed.'
    )


def _mf_step_note(session: dict) -> str:
    step = session.get("hr_hub_mf_step") or "title"
    locked = (
        f"Collected so far — title={session.get('hr_hub_mf_title')!r}, "
        f"category={session.get('hr_hub_mf_category')!r}, "
        f"content_len={_visible_text_len(session.get('hr_hub_mf_content') or '')}. "
    )
    ban = (
        "NEVER invent title, category, content, or ids. "
        "NEVER confirm or call create_message_format until step is ready and the user says yes."
    )
    if step == "ready":
        return (
            "Message Format ADD is READY for confirm only. "
            + locked
            + "On yes, call create_message_format with EXACTLY these session values "
            "(title, category, content). "
            "Say created ONLY if create_message_format returns success true. "
            + ban
        )
    next_map = {
        "title": "Title",
        "category": "Category",
        "content": "Message content",
    }
    nxt = next_map.get(step, step)
    return (
        f"Message Format ADD hard-step in progress. Current step={step}. "
        f"Ask ONLY the next field: {nxt}. Do not skip ahead. "
        + locked
        + ban
    )


def prepare_hr_hub_message_format_add(session: dict, message: str) -> tuple[str | None, str]:
    """Hard-step Message Format add: Title → Category → Content; early deny without permission."""
    text = (message or "").strip()
    access = session.get("access") or {}
    access_loaded = bool(session.get("access_loaded"))
    can_mf = (not access_loaded) or can_access(
        access, "messageFormat", "viewMessageFormats"
    )

    mf_followup = bool(session.get("hr_hub_mf_active"))
    if access_loaded and not can_mf and (
        _MF_WRITE_INTENT.search(text) or _MF_LIST_INTENT.search(text) or mf_followup
    ):
        _clear_mf_add_state(session)
        if _MF_LIST_INTENT.search(text) and not _MF_WRITE_INTENT.search(text):
            return "You do not have permission to view message formats.", ""
        return _PERM_DENY, ""

    if _MF_LIST_INTENT.search(text):
        _clear_mf_add_state(session)
        return None, (
            "Message Format LIST this turn: call list_message_formats with empty search "
            "and empty category unless the user named a filter. Reply ONLY from that "
            "latest data.items. If items is empty, say there are no records. Never reuse "
            "an older list. Never invent rows or a successful create."
        )

    if re.search(
        r"(?i)\b(?:show|list|view|get|add|create|apply)\s+(?:me\s+|my\s+|all\s+|an?\s+|the\s+|new\s+)*"
        r"(?:documents?|employee\s+of\s+(?:the\s+)?month|eom|fun\s+activit(?:y|ies)|vehicle\s+cards?)\b",
        text,
    ):
        _clear_mf_add_state(session)
        return None, ""

    if not re.search(r"(?i)\bmessage\s+formats?|\bmessages?\b", text):
        if not session.get("hr_hub_mf_active"):
            return None, ""

    if _MF_ADD_START.search(text):
        _clear_mf_add_state(session)
        session["hr_hub_mf_active"] = True
        session["hr_hub_mf_step"] = "title"
        session.pop("hr_hub_doc_old", None)
        session.pop("hr_hub_eom_has_winner", None)
        session.pop("hr_hub_eom_period", None)
        session.pop("hr_hub_fa_active", None)
        session.pop("hr_hub_fa_step", None)
        session.pop("hr_hub_vc_active", None)
        session.pop("hr_hub_vc_step", None)
        return _ask_title(), _mf_step_note(session)

    if not session.get("hr_hub_mf_active"):
        return None, ""

    step = session.get("hr_hub_mf_step") or "title"

    if is_confirmation_message(text) and step != "ready":
        ask = {
            "title": _ask_title(),
            "category": _ask_category(),
            "content": _ask_content(),
        }.get(step, _ask_title())
        return (
            "Message Format add is not complete yet — do not confirm.\n\n" + ask,
            _mf_step_note(session),
        )

    if step == "title":
        title = " ".join(text.split())
        if not title:
            return _ask_title(), _mf_step_note(session)
        if len(title) > 500:
            return (
                "Title must be 500 characters or fewer.\n\n" + _ask_title(),
                _mf_step_note(session),
            )
        session["hr_hub_mf_title"] = title[:500]
        session["hr_hub_mf_step"] = "category"
        return _ask_category(), _mf_step_note(session)

    if step == "category":
        category = " ".join(text.split())
        if not category:
            return _ask_category(), _mf_step_note(session)
        if len(category) > 120:
            return (
                "Category must be 120 characters or fewer.\n\n" + _ask_category(),
                _mf_step_note(session),
            )
        session["hr_hub_mf_category"] = category[:120]
        session["hr_hub_mf_step"] = "content"
        return _ask_content(), _mf_step_note(session)

    if step == "content":
        content = str(text or "").strip()
        if _visible_text_len(content) < 1:
            return (
                "Message content cannot be empty.\n\n" + _ask_content(),
                _mf_step_note(session),
            )
        if len(content) > 400000:
            return (
                "Message content is too long.\n\n" + _ask_content(),
                _mf_step_note(session),
            )
        session["hr_hub_mf_content"] = content
        session["hr_hub_mf_step"] = "ready"
        return _mf_summary(session), _mf_step_note(session)

    if is_confirmation_message(text):
        return None, _mf_step_note(session)
    return _mf_summary(session), _mf_step_note(session)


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


def _slim_message_format(row: dict) -> dict:
    if not isinstance(row, dict):
        return {}
    rid = row.get("id") or row.get("_id")
    out = {
        "id": str(rid) if rid else None,
        "title": row.get("title"),
        "category": row.get("category"),
        "content": row.get("content"),
        "order": row.get("order"),
        "created_by_name": row.get("createdByName") or row.get("created_by_name"),
        "created_at": row.get("createdAt") or row.get("created_at"),
        "updated_at": row.get("updatedAt") or row.get("updated_at"),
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


def _slim_list_payload(payload) -> dict:
    items_raw = _extract_items(payload)
    items = [_slim_message_format(row) for row in items_raw if isinstance(row, dict)]
    items = [row for row in items if row]
    out = {
        "success": True if not isinstance(payload, dict) else bool(payload.get("success", True)),
        "data": {
            "items": items,
            "count": len(items),
        },
    }
    if isinstance(payload, dict) and payload.get("message"):
        out["message"] = payload.get("message")
    return out


def _build_payload(
    *,
    title: str,
    category: str,
    content: str,
) -> tuple[dict | None, str | None]:
    title_text = " ".join(str(title or "").split())
    if not title_text:
        return None, "title is required."
    if len(title_text) > 500:
        return None, "title max 500 characters."
    category_text = " ".join(str(category or "").split())
    if not category_text:
        return None, "category is required."
    if len(category_text) > 120:
        return None, "category max 120 characters."
    content_text = str(content or "").strip()
    if _visible_text_len(content_text) < 1:
        return None, "Message content cannot be empty."
    if len(content_text) > 400000:
        return None, "content max 400000 characters."
    return {
        "title": title_text[:500],
        "category": category_text[:120],
        "content": content_text,
    }, None


def build_hr_hub_message_format_tools(token: str, session: dict) -> list:
    """HR Hub Message Format tools gated by session access."""
    client = HrHubMessageFormatClient(token)
    access = session.get("access") or {}
    access_loaded = bool(session.get("access_loaded"))

    def _can_view() -> bool:
        if not access_loaded:
            return True
        return can_access(access, "messageFormat", "viewMessageFormats")

    def _can_bulk() -> bool:
        if not access_loaded:
            return True
        return can_access(access, "messageFormat", "deleteAllRecords")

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
        def list_message_format_categories() -> str:
            """List existing Message Format category names from HRMS.
            Call when adding/editing and the user has not named a category yet.
            Never invent categories. Category is free text — user may type a new one.
            """
            if access_loaded and not _can_view():
                return _deny("view message formats")
            try:
                payload = client.list_categories()
                data = _unwrap_data(payload)
                categories = []
                if isinstance(data, dict):
                    raw = data.get("categories") or []
                    if isinstance(raw, list):
                        for item in raw:
                            if isinstance(item, dict) and item.get("name"):
                                categories.append(str(item.get("name")))
                            elif isinstance(item, str) and item.strip():
                                categories.append(item.strip())
                return _as_text(
                    {
                        "success": True,
                        "data": {"categories": categories},
                        "freshness": "LIVE_FROM_HRMS",
                    }
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def list_message_formats(
            search: str = "",
            category: str = "",
        ) -> str:
            """List HR Hub Message Format records.
            Show all / list all: leave search and category EMPTY.
            Pass a filter only when the user named that filter.
            Call AGAIN for every list question; reply ONLY from latest data.items.
            If items is empty, say no records. Never invent rows. Never reuse an older list.
            Use before edit/delete to get record id.
            """
            if access_loaded and not _can_view():
                return _deny("view message formats")
            params: dict = {}
            if search and str(search).strip():
                params["search"] = str(search).strip()[:500]
            if category and str(category).strip():
                params["category"] = str(category).strip()[:120]
            try:
                payload = client.list_records(params or None)
                slim = _slim_list_payload(payload)
                slim["freshness"] = "LIVE_FROM_HRMS — reply only from this result"
                return _as_text(slim)
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def get_message_format(record_id: str) -> str:
            """Get one Message Format by Mongo id from the latest list. Never invent id."""
            if access_loaded and not _can_view():
                return _deny("view message formats")
            oid = str(record_id or "").strip()
            if not oid:
                return _as_text(
                    {
                        "success": False,
                        "message": "record_id is required from the latest list_message_formats.",
                    }
                )
            try:
                payload = client.get_record(oid)
                data = _unwrap_data(payload)
                return _as_text(
                    {
                        "success": payload.get("success") if isinstance(payload, dict) else True,
                        "message": payload.get("message") if isinstance(payload, dict) else None,
                        "data": _slim_message_format(data) if isinstance(data, dict) else data,
                        "freshness": "LIVE_FROM_HRMS",
                    }
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        tools.extend(
            [
                list_message_format_categories,
                list_message_formats,
                get_message_format,
            ]
        )

        @tool
        def create_message_format(
            title: str,
            category: str,
            content: str,
        ) -> str:
            """Create a Message Format (Add Message).
            Collect in order: title → category → content.
            Confirm before calling. Never invent.
            Prefer Active HR Hub session values when add step is ready.
            """
            if access_loaded and not _can_view():
                return _deny("create message format")
            if session.get("hr_hub_mf_active") and session.get("hr_hub_mf_step") != "ready":
                return _as_text(
                    {
                        "success": False,
                        "message": (
                            "Message Format add is not complete yet. "
                            f"Still on step={session.get('hr_hub_mf_step')}. "
                            "Do not invent title, category, or content. Ask the next field only."
                        ),
                    }
                )
            blocked = _need_confirm()
            if blocked:
                return blocked
            if session.get("hr_hub_mf_active") and session.get("hr_hub_mf_step") == "ready":
                title = session.get("hr_hub_mf_title") or title
                category = session.get("hr_hub_mf_category") or category
                content = session.get("hr_hub_mf_content") or content
            payload, err = _build_payload(title=title, category=category, content=content)
            if err:
                return _as_text({"success": False, "message": err})
            try:
                result = client.create_record(payload)
                data = _unwrap_data(result)
                ok = result.get("success") if isinstance(result, dict) else True
                if ok:
                    _clear_mf_add_state(session)
                return _as_text(
                    {
                        "success": ok,
                        "message": result.get("message") if isinstance(result, dict) else None,
                        "data": _slim_message_format(data) if isinstance(data, dict) else data,
                        "action": "create",
                    }
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def update_message_format(
            record_id: str,
            title: str,
            category: str,
            content: str,
        ) -> str:
            """Update/edit a Message Format by Mongo id from the latest list.
            Full body preferred (title, category, content). If user did not say what to change,
            ask first. Preserve unchanged fields from latest list/get.
            Confirm before calling. Never invent id.
            """
            if access_loaded and not _can_view():
                return _deny("update message format")
            blocked = _need_confirm()
            if blocked:
                return blocked
            oid = str(record_id or "").strip()
            if not oid:
                return _as_text(
                    {
                        "success": False,
                        "message": "record_id is required from the latest list_message_formats.",
                    }
                )
            existing: dict = {}
            try:
                existing_payload = client.get_record(oid)
                existing_data = _unwrap_data(existing_payload)
                if isinstance(existing_data, dict):
                    existing = existing_data
            except HrmsApiError:
                existing = {}

            if not str(title or "").strip() and existing.get("title") is not None:
                title = str(existing.get("title") or "")
            if not str(category or "").strip() and existing.get("category") is not None:
                category = str(existing.get("category") or "")
            if not str(content or "").strip() and existing.get("content") is not None:
                content = str(existing.get("content") or "")

            payload, err = _build_payload(title=title, category=category, content=content)
            if err:
                return _as_text({"success": False, "message": err})
            try:
                result = client.update_record(oid, payload)
                data = _unwrap_data(result)
                return _as_text(
                    {
                        "success": result.get("success") if isinstance(result, dict) else True,
                        "message": result.get("message") if isinstance(result, dict) else None,
                        "data": _slim_message_format(data) if isinstance(data, dict) else data,
                        "action": "update",
                    }
                )
            except HrmsApiError as exc:
                return _error_text(exc)

        @tool
        def delete_message_format(record_id: str) -> str:
            """Delete one Message Format by Mongo id from the latest list (soft delete).
            Requires confirmation. Never invent id.
            """
            if access_loaded and not _can_view():
                return _deny("delete message format")
            blocked = _need_confirm()
            if blocked:
                return blocked
            oid = str(record_id or "").strip()
            if not oid:
                return _as_text(
                    {
                        "success": False,
                        "message": "record_id is required from the latest list_message_formats.",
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
                create_message_format,
                update_message_format,
                delete_message_format,
            ]
        )

    if _can_bulk():

        @tool
        def bulk_delete_message_formats(record_ids: str) -> str:
            """Delete All / bulk-delete Message Format records.
            record_ids: comma-separated Mongo ids ONLY from list_message_formats
            called THIS turn for the asked filter. Confirm that latest count first.
            Never invent ids. Never reuse an older chat list.
            """
            if access_loaded and not _can_bulk():
                return _deny("bulk delete message formats")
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
                            "record_ids required from the latest list_message_formats. "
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

        tools.append(bulk_delete_message_formats)

    return tools
