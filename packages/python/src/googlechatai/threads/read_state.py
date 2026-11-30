"""Read and update the calling user's position within a Google Chat thread."""

from __future__ import annotations

import re
from typing import Any, Literal

from ..capabilities import (
    CHAT_USERS_READSTATE_READONLY_SCOPE,
    CHAT_USERS_READSTATE_WRITE_SCOPE,
)
from ..execute import execute_chat_plan

_THREAD_NAME = re.compile(
    r"spaces/([A-Za-z0-9._~!$&'()*+,;=:@-]+)/threads/([A-Za-z0-9._~!$&'()*+,;=:@-]+)"
)
_AuthMode = Literal["user", "app"]


def _read_state_name(thread: str) -> str:
    match = _THREAD_NAME.fullmatch(thread) if isinstance(thread, str) else None
    if match is None or any(part in (".", "..") for part in match.groups()):
        raise TypeError(
            "Expected thread to use the resource name format spaces/{space}/threads/{thread}."
        )
    return f"users/me/{thread}/threadReadState"


def _thread_read_state_plan(
    thread: str, auth_mode: _AuthMode, last_read_time: str | None = None
) -> dict[str, Any]:
    name = _read_state_name(thread)
    write = last_read_time is not None
    user_auth = auth_mode == "user"
    request = {
        "resource": (
            "users.spaces.threads.updateThreadReadState"
            if write
            else "users.spaces.threads.getThreadReadState"
        ),
        "method": "PATCH" if write else "GET",
        "path": f"/v1/{name}",
        "query": {"updateMask": "lastReadTime"} if write else {},
        "body": {"name": name, "lastReadTime": last_read_time} if write else None,
    }
    if write:
        # An ambiguous retry could rewind a more recent read-state change.
        request["idempotent"] = False
    return {
        "kind": "chat.call_plan",
        "operation": "threads.read_state.update" if write else "threads.read_state.get",
        "dryRun": True,
        "capability": {
            "ok": user_auth,
            "authMode": auth_mode,
            "requiredScopes": [
                CHAT_USERS_READSTATE_WRITE_SCOPE
                if write
                else CHAT_USERS_READSTATE_READONLY_SCOPE
            ],
            "reasons": [] if user_auth else [
                "Google Chat thread read state requires user authentication."
            ],
        },
        "requests": [request],
        "idempotency": {"requestId": None, "clientMessageId": None},
        "safety": {"liveAllowed": False, "directMessage": False, "notes": []},
        "warnings": [],
    }


def plan_get_thread_read_state(
    thread: str, *, auth_mode: _AuthMode = "user"
) -> dict[str, Any]:
    return _thread_read_state_plan(thread, auth_mode)


def plan_update_thread_read_state(
    thread: str, *, last_read_time: str, auth_mode: _AuthMode = "user"
) -> dict[str, Any]:
    if not isinstance(last_read_time, str) or not last_read_time.strip():
        raise TypeError("Expected lastReadTime to be an RFC 3339 timestamp string.")
    return _thread_read_state_plan(thread, auth_mode, last_read_time)


def get_thread_read_state(
    thread: str, *, auth_mode: _AuthMode = "user", **execution_options: Any
) -> dict[str, Any]:
    """Execute a GET plan with the usual executor options, defaulting to dry run."""
    execution_options["override_capability"] = False
    return execute_chat_plan(
        plan_get_thread_read_state(thread, auth_mode=auth_mode), **execution_options
    )


def update_thread_read_state(
    thread: str,
    *,
    last_read_time: str,
    auth_mode: _AuthMode = "user",
    **execution_options: Any,
) -> dict[str, Any]:
    """Set the read position to an RFC 3339 timestamp, possibly moving backward."""
    execution_options["override_capability"] = False
    return execute_chat_plan(
        plan_update_thread_read_state(
            thread, last_read_time=last_read_time, auth_mode=auth_mode
        ),
        **execution_options,
    )
