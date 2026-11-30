"""comitia's library entry point: consultations and panels from Python.

This is the supported contract. Before 1.0 a minor release may change it, with a
migration note, so pin a minor series (``comitia>=X.Y.0,<X.(Y+1).0``).

The names and arguments are those ``crossby.api`` used for the same engine, so a
program moving from ``crossby.api`` changes only its import. ``converse`` is the
two-agent consultation (``run_conversation``); ``panel`` is a lead consulting
read-only members by id. There is no approval gate here: approval presets apply
to comitia's commands, and a program can start agents through crossby anyway.
"""

from __future__ import annotations

from comitia.discussion.api import continue_panel, panel, read_conversation, read_panel
from comitia.discussion.converse import (
    ConversationResult,
    ConverseError,
    ConverseTurn,
    StopReason,
)
from comitia.discussion.converse import Participant as ConverseParticipant
from comitia.discussion.converse import Role as ConverseRole
from comitia.discussion.converse import run_conversation as converse
from comitia.discussion.journal import ConversationEvent, EventSink, EventType
from comitia.discussion.panel import (
    HumanBackend,
    HumanInput,
    HumanReply,
    InputRequest,
    Lead,
    Member,
    PanelError,
    PanelResult,
    PanelSpec,
    PanelTurn,
    ProtocolError,
    render_panel_transcript,
)

__all__ = [
    "ConversationEvent",
    "ConversationResult",
    "ConverseError",
    "ConverseParticipant",
    "ConverseRole",
    "ConverseTurn",
    "EventSink",
    "EventType",
    "HumanBackend",
    "HumanInput",
    "HumanReply",
    "InputRequest",
    "Lead",
    "Member",
    "PanelError",
    "PanelResult",
    "PanelSpec",
    "PanelTurn",
    "ProtocolError",
    "StopReason",
    "continue_panel",
    "converse",
    "panel",
    "read_conversation",
    "read_panel",
    "render_panel_transcript",
]
