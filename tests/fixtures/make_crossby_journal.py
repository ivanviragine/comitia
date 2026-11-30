"""Write ``crossby-0.63-journal.jsonl`` here, as ``crossby converse`` 0.63 writes it.

Run it with that crossby, outside this project's environment:

    uv run --no-project --with crossby==0.63.2 python tests/fixtures/make_crossby_journal.py

It drives crossby's own consultation engine, the one ``crossby converse`` runs, with
scripted replies in place of real agents. So the journal is in crossby's own format,
not a copy of it.
"""

from __future__ import annotations

import threading
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from crossby.models.ai import (
    AIToolID,
    EffortLevel,
    HeadlessEvent,
    HeadlessEventKind,
    HeadlessSessionRequest,
    HeadlessSessionResult,
    HeadlessTerminalStatus,
    Restriction,
    RestrictionChannel,
    RestrictionState,
    TokenUsage,
)
from crossby.services import converse
from crossby.services.journal import Journal

OUT = Path(__file__).with_name("crossby-0.63-journal.jsonl")
# A folder that exists on any machine, so the journal names no one's own paths.
PROJECT = Path("/tmp")
GOAL = "Is gate 1 ready to ship?"
REPLIES = [
    "Who owns gate 1?\nNEXT: ASK",
    "Nobody: the spec names no owner.",
    "Gate 1 needs an owner before it ships.\nNEXT: DONE",
]
VERSIONS = {AIToolID.CLAUDE: "2.1.280", AIToolID.CODEX: "0.156.1"}


class ScriptedRunner:
    """Answers each turn from ``REPLIES``; a new session gets its own id."""

    def __init__(self) -> None:
        self.replies = list(REPLIES)
        self.sessions = 0

    def preflight(self, tool: AIToolID, request: HeadlessSessionRequest) -> Any:
        # The engine reads only these two fields of the preflight report.
        enforced = RestrictionState.ENFORCED
        return SimpleNamespace(
            detected_version=VERSIONS[tool],
            restrictions=(
                Restriction(channel=RestrictionChannel.FILE_EDITS, state=enforced),
                Restriction(channel=RestrictionChannel.SHELL_WRITES, state=enforced),
            ),
        )

    def run(
        self,
        tool: AIToolID,
        request: HeadlessSessionRequest,
        cancel_event: threading.Event,
        on_event: Any = None,
    ) -> HeadlessSessionResult:
        session = request.resume_id
        if session is None:
            self.sessions += 1
            session = f"{tool.value}-session-{self.sessions}"
        status = HeadlessTerminalStatus.SUCCEEDED
        return HeadlessSessionResult(
            tool=tool,
            version=VERSIONS[tool],
            status=status,
            events=(
                HeadlessEvent(sequence=1, kind=HeadlessEventKind.TERMINAL, terminal_status=status),
            ),
            final_text=self.replies.pop(0),
            session_id=session,
            usage=TokenUsage(input_tokens=1200, output_tokens=80),
            duration_seconds=4.0,
        )


def main() -> None:
    OUT.unlink(missing_ok=True)
    journal = Journal(uuid.uuid4().hex, path=OUT)
    try:
        converse.run_conversation(
            GOAL,
            converse.make_participants(
                AIToolID.CLAUDE,
                AIToolID.CODEX,
                asker_model="claude-opus-5-5",
                asker_effort=EffortLevel.HIGH,
                responder_model="gpt-6",
            ),
            working_dir=PROJECT,
            max_rounds=5,
            runner=ScriptedRunner(),
            journal=journal,
        )
    finally:
        journal.close()
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
