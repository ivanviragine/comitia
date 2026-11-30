"""The transcript model a consultation's summary is built from.

Copied from crossby v0.71.0: ``ToolCall``, ``SessionRef``, ``ConversationTurn``
and ``ConversationTranscript`` from ``crossby/handoff/models.py``, and
``render_turn`` with its helper ``_short_args`` from
``crossby/handoff/summarizer.py``.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from crossby.api import AIToolID
from pydantic import BaseModel, Field

Role = Literal["user", "assistant", "tool", "system"]


class ToolCall(BaseModel):
    """A single tool/function call recorded in a transcript turn."""

    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    call_id: str | None = None


class SessionRef(BaseModel):
    """Pointer to an on-disk session for a specific tool.

    ``cwd`` is None when the source format does not record it.
    """

    tool_id: AIToolID
    session_id: str
    path: Path
    started_at: datetime
    cwd: Path | None = None


class ConversationTurn(BaseModel):
    """A single message/event in a conversation transcript."""

    role: Role
    content: str
    tool_calls: list[ToolCall] = Field(default_factory=list)
    # Associates a tool-result turn with its originating ToolCall.call_id.
    tool_call_id: str | None = None
    file_refs: list[Path] = Field(default_factory=list)
    timestamp: datetime | None = None


class ConversationTranscript(BaseModel):
    """The full transcript returned by every session reader."""

    session_ref: SessionRef
    turns: list[ConversationTurn] = Field(default_factory=list)
    truncated: bool = False


def render_turn(turn: ConversationTurn) -> str:
    """Render a transcript turn for inclusion in the summarizer prompt."""
    header = f"[{turn.role}]"
    if turn.tool_call_id is not None:
        header += f" call_id={turn.tool_call_id}"
    if turn.timestamp is not None:
        header += f" {turn.timestamp.isoformat()}"
    body = turn.content or ""
    tool_calls = ""
    if turn.tool_calls:
        call_lines = []
        for call in turn.tool_calls:
            call_id = f" call_id={call.call_id}" if call.call_id is not None else ""
            call_lines.append(f"  - tool_call: {call.name}({_short_args(call.arguments)}){call_id}")
        tool_calls = "\n" + "\n".join(call_lines)
    file_refs = ""
    if turn.file_refs:
        file_refs = "\n  files: " + ", ".join(str(p) for p in turn.file_refs)
    return f"{header}\n{body}{tool_calls}{file_refs}".rstrip()


def _short_args(args: dict[str, Any], max_len: int = 200) -> str:
    rendered = json.dumps(args, default=str, sort_keys=True)
    if len(rendered) > max_len:
        return rendered[: max_len - 3] + "..."
    return rendered
