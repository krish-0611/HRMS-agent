from __future__ import annotations

from contextlib import contextmanager

import psycopg
from langchain_core.messages import AIMessage, HumanMessage

from core.config import settings

AGENT_KEY_HRMS = "hrms"
# Backward-compatible alias (older imports / docs).
AGENT_KEY_LEAVE = AGENT_KEY_HRMS
TABLE = "hrms_ai_agent_chat"

_VALID_MODULES = frozenset(
    {
        "leave",
        "holiday",
        "support",
        "overtime",
        "attendance",
        "device",
        "hr_hub",
        "dashboard",
    }
)


@contextmanager
def _conn():
    if not settings.DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not set")
    with psycopg.connect(settings.DATABASE_URL) as connection:
        yield connection


def assert_session_owner(session_id: str, user_id: str) -> None:
    """Same session_id cannot belong to another user (survives restart)."""
    with _conn() as connection:
        row = connection.execute(
            f"""
            SELECT user_id
            FROM {TABLE}
            WHERE session_id = %s
            ORDER BY id ASC
            LIMIT 1
            """,
            (session_id,),
        ).fetchone()
    if row and str(row[0]) != str(user_id):
        raise PermissionError("This session_id belongs to another user")


def load_chat_messages(
    *,
    agent_key: str,
    session_id: str,
    user_id: str,
    limit: int | None = None,
) -> list:
    """Load chat rows for a session. When limit is set, only the latest N rows."""
    with _conn() as connection:
        if limit is not None and limit > 0:
            rows = connection.execute(
                f"""
                SELECT role, content
                FROM (
                    SELECT role, content, created_at, id
                    FROM {TABLE}
                    WHERE agent_key = %s
                      AND session_id = %s
                      AND user_id = %s
                    ORDER BY created_at DESC, id DESC
                    LIMIT %s
                ) recent
                ORDER BY created_at ASC, id ASC
                """,
                (agent_key, session_id, user_id, int(limit)),
            ).fetchall()
        else:
            rows = connection.execute(
                f"""
                SELECT role, content
                FROM {TABLE}
                WHERE agent_key = %s
                  AND session_id = %s
                  AND user_id = %s
                ORDER BY created_at ASC, id ASC
                """,
                (agent_key, session_id, user_id),
            ).fetchall()

    messages = []
    for role, content in rows:
        text = (content or "").strip()
        if not text:
            continue
        if role == "human":
            messages.append(HumanMessage(content=text))
        elif role == "ai":
            messages.append(AIMessage(content=text))
    return messages


def save_chat_message(
    *,
    agent_key: str,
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
    text = (content or "").strip()
    if not text:
        return
    mode = (input_mode or "chat").strip().lower()
    if mode not in ("chat", "voice"):
        mode = "chat"
    msg_role = (role or "").strip().lower()
    if msg_role not in ("human", "ai"):
        raise ValueError("role must be human or ai")

    module = (agent_module or "").strip().lower() or None
    if module and module not in _VALID_MODULES:
        module = None

    with _conn() as connection:
        connection.execute(
            f"""
            INSERT INTO {TABLE} (
                agent_key,
                agent_module,
                session_id,
                user_id,
                role_key,
                role_id,
                input_mode,
                role,
                content,
                input_tokens,
                output_tokens,
                total_tokens
            ) VALUES (
                %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
            )
            """,
            (
                agent_key,
                module,
                session_id,
                user_id,
                role_key,
                role_id,
                mode,
                msg_role,
                text,
                input_tokens,
                output_tokens,
                total_tokens,
            ),
        )
        connection.commit()
