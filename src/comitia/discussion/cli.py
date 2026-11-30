"""comitia converse / comitia panel: quick consultations from the terminal.

Copied from crossby v0.71.0 (``crossby/cli/converse.py`` without ``ask``, and
``crossby/cli/panel.py``), imports aside. Like crossby's, both commands never
prompt (unless the project's approval preset is ``strict``), write progress to
stderr, and keep stdout for the result so they can be piped or scripted.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import queue
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any

import typer

from comitia.discussion.console import console

if TYPE_CHECKING:
    from crossby.api import AIToolID, EffortLevel
    from rich.console import RenderableType
    from rich.live import Live

    from comitia.discussion.config import PanelConfig
    from comitia.discussion.converse import ConversationResult, ConverseTurn, Participant
    from comitia.discussion.journal import ConversationEvent, Journal
    from comitia.discussion.panel import PanelResult, PanelSpec
    from comitia.discussion.panel_view import PanelView


def converse(
    asker_tool: str | None = typer.Argument(
        None, metavar="ASKER", help="Agent that holds the goal and asks (e.g. claude)."
    ),
    responder_tool: str | None = typer.Argument(
        None, metavar="RESPONDER", help="Agent that answers (e.g. codex)."
    ),
    continue_dir: Path | None = typer.Option(
        None,
        "--continue",
        help=(
            "Continue the consultation saved in this directory (its events.jsonl): both "
            "sides resume their sessions and --max-rounds more answers are allowed."
        ),
    ),
    goal: str | None = typer.Option(
        None, "--goal", "-g", help="What the asker should find out. Only the asker sees it."
    ),
    goal_file: Path | None = typer.Option(
        None, "--goal-file", help="Read the goal from this file instead."
    ),
    max_rounds: int = typer.Option(
        5,
        "--max-rounds",
        help="Most questions the asker may send before it must answer (with --continue: more).",
    ),
    timeout: float = typer.Option(
        1800.0, "--timeout", help="Seconds for the whole consultation (summary excluded)."
    ),
    turn_timeout: float = typer.Option(600.0, "--turn-timeout", help="Seconds per message."),
    asker_model: str | None = typer.Option(None, "--asker-model", help="Model for the asker."),
    responder_model: str | None = typer.Option(
        None, "--responder-model", help="Model for the responder."
    ),
    asker_effort: str | None = typer.Option(
        None, "--asker-effort", help="Reasoning effort for the asker, where its tool supports it."
    ),
    responder_effort: str | None = typer.Option(
        None,
        "--responder-effort",
        help="Reasoning effort for the responder, where its tool supports it.",
    ),
    summary: bool = typer.Option(
        False, "--summary", help="Also write a neutral summary.md of the whole consultation."
    ),
    summarizer_tool: str | None = typer.Option(
        None,
        "--summarizer-tool",
        help="Tool that writes the --summary (defaults to the asker's tool).",
    ),
    summarizer_model: str | None = typer.Option(
        None,
        "--summarizer-model",
        help="Model for the --summary (defaults to the asker's, when on the asker's tool).",
    ),
    summarizer_effort: str | None = typer.Option(
        None,
        "--summarizer-effort",
        help="Reasoning effort for the --summary (defaults to the asker's, on the asker's tool).",
    ),
    output_dir: Path | None = typer.Option(
        None,
        "--output-dir",
        help="Directory for transcript.md (default: .crossby/conversations/<timestamp>/).",
    ),
    as_json: bool = typer.Option(False, "--json", help="Print a JSON result object."),
    quiet: bool = typer.Option(
        False, "--quiet", "-q", help="Do not print messages as they arrive."
    ),
    responder_path: Path | None = typer.Option(
        None,
        "--responder-path",
        help="Folder the responder runs in, with its own files and setup (default: --path).",
    ),
    allow_project_hooks: bool = typer.Option(
        False,
        "--allow-project-hooks",
        help=(
            "Do not warn when a read-only responder or summarizer's folder has hooks the tool "
            "would run, which can change files (it runs and warns by default)."
        ),
    ),
    path: Path = typer.Option(Path("."), "--path", help="Project root directory (the asker's)."),
) -> None:
    """Let one AI coding agent consult another, headless, until it has its answer.

    The ASKER holds the goal. It decides what to ask, judges each answer,
    asks follow-up questions, and ends with its final answer. The RESPONDER
    is never sent the goal; it gets the asker's messages as written and only
    answers, from its own folder (--responder-path), read-only: it can read and
    search but not change files. Each side keeps its own session, resumed every
    turn and sent only the newest message, whole; a CLI build whose resume was
    not verified is refused before anything starts. Messages and progress go to
    stderr and the asker's final answer to stdout (in a terminal, where both
    show, it appears once); transcript.md is saved after every message.

    Exit codes: 0 answered, 2 stopped by the round or time limit, 1 failed,
    130 interrupted.

    Examples::

        comitia converse claude codex --goal "Check whether this diagnosis is sound: ..."
        comitia converse claude cursor --goal-file goal.md --max-rounds 3 --json
    """
    from comitia.discussion import converse as engine
    from comitia.discussion.journal import (
        JOURNAL_FILE,
        Journal,
        JournalError,
        JournalExistsError,
    )

    # Everything that can refuse the call is checked before a journal exists,
    # so a refused fresh run leaves no journal behind to block a retry.
    chosen_summarizer = (
        _headless_tool(summarizer_tool, "--summarizer-tool")
        if summary and summarizer_tool is not None
        else None
    )
    efforts = {
        "asker": _effort(asker_effort, "--asker-effort"),
        "responder": _effort(responder_effort, "--responder-effort"),
        "summarizer": _effort(summarizer_effort, "--summarizer-effort"),
    }
    prior: ConversationResult | None = None
    responder_root: Path | None
    journal: Journal | None = None
    if continue_dir is not None:
        prior, out_dir, journal = _load_continuation(
            continue_dir,
            conflicting={
                "ASKER": asker_tool,
                "RESPONDER": responder_tool,
                "--goal": goal,
                "--goal-file": goal_file,
                "--asker-model": asker_model,
                "--responder-model": responder_model,
                "--asker-effort": asker_effort,
                "--responder-effort": responder_effort,
                "--responder-path": responder_path,
                "--output-dir": output_dir,
            },
        )
        asker, responder = prior.asker, prior.responder
        asker_id = asker.tool
        goal_text = prior.goal
        try:
            project_root = _project_root(prior.folders[engine.Role.ASKER], "the asker's folder")
            responder_root = _project_root(
                prior.folders[engine.Role.RESPONDER], "the responder's folder"
            )
        except BaseException:
            journal.close()
            raise
        started_at = prior.started_at
    else:
        if asker_tool is None or responder_tool is None:
            console.error("Name the ASKER and RESPONDER tools, or --continue a consultation.")
            raise typer.Exit(1)
        project_root = _project_root(path)
        responder_root = (
            _project_root(responder_path, "--responder-path")
            if responder_path is not None
            else None
        )
        asker_id = _headless_tool(asker_tool, "ASKER")
        responder_id = _headless_tool(responder_tool, "RESPONDER")
        goal_text = _read_text_input(goal, goal_file, what="goal", hint="--goal or --goal-file")
        asker, responder = engine.make_participants(
            asker_id,
            responder_id,
            asker_model=asker_model,
            responder_model=responder_model,
            asker_effort=efforts["asker"],
            responder_effort=efforts["responder"],
        )
        started_at = datetime.now(tz=UTC)
        out_dir = (
            output_dir.resolve()
            if output_dir is not None
            else engine.conversation_dir(project_root, started_at)
        )
    summarizer_id = (chosen_summarizer or asker_id) if summary else None
    # On the asker's own tool the summary keeps the asker's model and effort.
    same_tool = summarizer_id == asker.tool
    summary_model = summarizer_model or (asker.model if same_tool else None)
    summary_effort = efforts["summarizer"] or (asker.effort if same_tool else None)
    try:
        _approve_if_strict(project_root, "converse", "Start this consultation?", as_json=as_json)
    except BaseException:
        if journal is not None:
            journal.close()
        raise
    if journal is None:
        try:
            # Created exclusively: a fresh run never appends to another journal.
            journal = Journal(uuid.uuid4().hex, path=out_dir / JOURNAL_FILE)
        except JournalExistsError:
            console.error(
                f"{out_dir} already holds a consultation; --continue it or choose another "
                "--output-dir."
            )
            raise typer.Exit(1) from None
        except JournalError as exc:
            console.error(str(exc))
            raise typer.Exit(1) from None

    transcript_path = out_dir / "transcript.md"
    folders = {
        engine.Role.ASKER: project_root,
        engine.Role.RESPONDER: responder_root or project_root,
    }
    completed: list[ConverseTurn] = list(prior.turns) if prior is not None else []
    allowed = (prior.rounds if prior is not None else 0) + max_rounds
    waiting = _TurnWait()

    tools_shown = False

    def on_turn_start(number: int, speaker: Participant) -> None:
        nonlocal tools_shown
        if quiet:
            return
        if not tools_shown:
            # Both sides were checked before the first turn of this run.
            tools_shown = True
            _show_tools(journal.events)
        if console.err.is_terminal:
            # The line updates with the elapsed time and is replaced by the turn.
            waiting.start(f"[{number}] {speaker.label} is writing…")
        else:
            _stderr(f"[step.count]\\[{number}][/] {speaker.label} is writing…")

    def on_turn(turn: ConverseTurn) -> None:
        waiting.stop()
        # Persist before printing, so a crash or Ctrl-C keeps every completed turn.
        completed.append(turn)
        partial = engine.render_partial_transcript(
            goal=goal_text,
            asker=asker,
            responder=responder,
            max_rounds=allowed,
            started_at=started_at,
            turns=completed,
            folders=folders,
        )
        try:
            _write(transcript_path, partial)
        except OSError as exc:
            # The previous transcript is intact (the write is atomic), and the
            # next turn or the final write tries again; don't end the consultation.
            console.warn(f"Could not save the transcript after turn {turn.number}: {exc}")
        if not quiet:
            _show_turn(turn, heading=console.err.is_terminal)

    try:
        if not quiet:
            _show_start(asker, responder, folders[engine.Role.RESPONDER], project_root)
            if prior is not None:
                _stderr(f"[dim]      {_escape(_continuing(prior))}[/]")
            more = " more" if prior is not None else ""
            questions = "question" if max_rounds == 1 else "questions"
            _stderr(
                f"[dim]      limits: up to {max_rounds}{more} {questions}, "
                f"{_duration(timeout)} in all, {_duration(turn_timeout)} per turn[/]"
            )
            _stderr(f"[dim]      transcript: {_escape(str(transcript_path))}[/]")
            if journal.path is not None:
                _stderr(f"[dim]      events:     {_escape(str(journal.path))}[/]")
        result = engine.run_conversation(
            goal_text,
            (asker, responder),
            working_dir=project_root,
            responder_dir=responder_root,
            max_rounds=max_rounds,
            timeout_seconds=timeout,
            turn_timeout_seconds=turn_timeout,
            on_turn_start=on_turn_start,
            on_turn=on_turn,
            allow_project_hooks=allow_project_hooks,
            journal=journal,
            resume=prior,
        )
    except engine.ConverseError as exc:
        console.error(str(exc))
        raise typer.Exit(1) from None
    finally:
        waiting.stop()  # a failed or interrupted turn never reaches on_turn
        journal.close()
    if journal.store_error is not None:
        console.warn(f"The event journal is incomplete: {journal.store_error}")

    _write(transcript_path, engine.render_transcript(result))

    summary_path: Path | None = None
    summary_body: str | None = None
    summary_error: str | None = None
    exit_code = result.exit_code
    if summarizer_id is not None and result.turns and not _interrupted(result):
        summary_body, summary_error, interrupted = _summarize(
            result,
            transcript_path,
            summarizer_id,
            project_root,
            model=summary_model,
            effort=summary_effort,
            quiet=quiet,
            allow_project_hooks=allow_project_hooks,
        )
        if interrupted:
            exit_code = engine.EXIT_CODES[engine.StopReason.INTERRUPTED]
        if summary_body is not None:
            summary_path = out_dir / "summary.md"
            _write(summary_path, engine.render_summary(result, summary_body))

    _report(
        result,
        transcript_path=transcript_path,
        events_path=journal.path,
        run_id=journal.run_id,
        summary_path=summary_path,
        summary_body=summary_body,
        summary_error=summary_error,
        as_json=as_json,
        # In a terminal stdout and stderr share the screen, where the final
        # answer was just shown as the last message: print it only once.
        answer_shown=not quiet and sys.stdout.isatty() and console.err.is_terminal,
        # A saved journal of a consultation without its answer can go on. A
        # final answer committed before Ctrl-C reads as answered to --continue.
        continue_dir=(
            out_dir
            if not result.answered
            and not any(turn.is_final_answer for turn in result.turns)
            and journal.store_error is None
            and journal.path is not None
            else None
        ),
    )
    if exit_code:
        raise typer.Exit(exit_code)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _approve_if_strict(path: Path, command: str, question: str, *, as_json: bool) -> None:
    """Under ``approval: strict``, the user's own approval before anything starts.

    Under ``host`` and ``none`` these commands never ask: a person who types one ran it,
    and an agent's host has already applied its own permission flow to it.
    """
    from comitia import cli as commands
    from comitia import store
    from comitia.settings import SettingsError, load_settings

    root = store.project_root(path)
    try:
        approval = load_settings(root).approval
    except SettingsError as exc:
        console.error(str(exc))
        raise typer.Exit(1) from None
    if approval == "strict":
        commands._approve(root, command, question, as_json=as_json, approval="strict")


def _project_root(path: Path, flag: str = "--path") -> Path:
    root = path.resolve()
    if not root.is_dir():
        console.error(f"{flag} is not a directory: {root}")
        raise typer.Exit(1)
    return root


def _headless_tool(value: str, name: str) -> AIToolID:
    from crossby.ai_tools import AbstractAITool
    from crossby.api import AIToolID

    usable = sorted(
        tid.value
        for tid in AbstractAITool.available_tools()
        if AbstractAITool.get(tid).capabilities().headless.managed_supported
    )
    choices = f"Choose one of: {', '.join(usable)}."
    try:
        tool_id = AIToolID(value)
    except ValueError:
        where = "" if name == "TOOL" else f" for {name}"
        console.error(f"Unknown tool {value!r}{where}. {choices}")
        raise typer.Exit(1) from None
    if tool_id.value not in usable:
        role = "" if name == "TOOL" else f", so it can't be the {name}"
        console.error(f"{tool_id.value} can't run headless sessions{role}. {choices}")
        raise typer.Exit(1)
    return tool_id


def _read_text_input(
    value: str | None,
    file: Path | None,
    *,
    what: str,
    hint: str,
) -> str:
    if value is not None and file is not None:
        console.error(f"Pass the {what} once, as {hint}; not both.")
        raise typer.Exit(1)
    if file is not None:
        try:
            text = file.read_text(encoding="utf-8")
        except OSError as exc:
            console.error(f"Cannot read {what} file {file}: {exc}")
            raise typer.Exit(1) from None
    elif value == "-":
        text = sys.stdin.read()
    elif value is not None:
        text = value
    else:
        console.error(f"A {what} is required: pass it as {hint}.")
        raise typer.Exit(1)
    if not text.strip():
        console.error(f"The {what} is empty.")
        raise typer.Exit(1)
    return text.strip()


def _effort(value: str | None, flag: str = "--effort") -> EffortLevel | None:
    from crossby.api import EffortLevel

    if value is None:
        return None
    try:
        return EffortLevel(value)
    except ValueError:
        choices = ", ".join(level.value for level in EffortLevel)
        console.error(f"Unknown {flag} {value!r}. Choose one of: {choices}.")
        raise typer.Exit(1) from None


def _write(path: Path, text: str) -> None:
    """Replace ``path`` atomically, so a failed write keeps the previous content.

    The transcript is rewritten after every turn; a truncating write that
    failed part-way would erase every turn saved so far.
    """
    # On POSIX, invalid bytes in argv (e.g. --goal) arrive as lone surrogates,
    # which strict UTF-8 cannot encode; replace them rather than fail.
    _atomic_write_text(path, text.encode("utf-8", "replace").decode("utf-8"))


def _atomic_write_text(path: Path, text: str) -> None:
    """Write ``text`` through a unique temporary file in ``path``'s folder, then rename it.

    The rename is atomic, so a write that fails part-way leaves the old file whole.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    temporary = Path(name)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _show_start(asker: Participant, responder: Participant, folder: Path, root: Path) -> None:
    """One line on who consults whom, and where the read-only responder runs."""

    def name(participant: Participant) -> str:
        settings = participant.settings
        return participant.tool.value + (f" ({settings})" if settings else "")

    where = "the asker's folder" if folder == root else str(folder)
    _stderr(
        f"  [step]▸[/] {_escape(name(asker))} asks {_escape(name(responder))}"
        f" [dim](read-only, in {_escape(where)})[/]"
    )


def _show_turn(turn: ConverseTurn, *, heading: bool = False) -> None:
    """Print a finished turn; ``heading`` replaces the live "is writing" line."""
    from comitia.discussion.converse import turn_footer

    who = "final answer" if turn.is_final_answer else turn.role.value
    title = f"{who} ({turn.tool.value})"
    if heading:
        _stderr(f"[step.count]\\[{turn.number}][/] {_escape(title)}")
    sys.stderr.write(f"\n{turn.text or '(empty message)'}\n\n")
    footer = turn_footer(turn) if heading else f"{title} · {turn_footer(turn)}"
    _stderr(f"[dim]      {_escape(footer)}[/]")
    sys.stderr.flush()


def _continuing(prior: ConversationResult) -> str:
    """``continuing after 3 messages; it had stopped on the time limit``."""
    from comitia.discussion.converse import StopReason

    count = len(prior.turns)
    why = {
        StopReason.ROUND_LIMIT: "it had reached its question limit",
        StopReason.TIMEOUT: "it had stopped on the time limit",
        StopReason.INTERRUPTED: "it had been interrupted",
        StopReason.FAILED: "a session had failed",
    }.get(prior.stop_reason, f"it had stopped ({prior.stop_reason.value})")
    return f"continuing after {count} message{'' if count == 1 else 's'}; {why}"


def _show_tools(events: Sequence[ConversationEvent]) -> None:
    """``tools: claude 2.1.317 · codex 0.166.0``, from this run's checks."""
    from comitia.discussion.journal import EventType
    from comitia.discussion.panel_view import version_number

    versions: dict[str, str | None] = {}
    warnings: dict[str, None] = {}
    for event in events:
        if event.type is EventType.PARTICIPANT_READY:
            tool = str(event.data.get("tool"))
            versions.setdefault(tool, version_number(event.data.get("version")))
            warnings.update(dict.fromkeys(event.data.get("warnings") or ()))
    if versions:
        tools = " · ".join(name + (f" {v}" if v else "") for name, v in versions.items())
        _stderr(f"[dim]      tools: {_escape(tools)}[/]")
    for warning in warnings:
        console.warn(_escape(str(warning)))


def _duration(seconds: float) -> str:
    """``42s``, ``3m 05s``, ``30m``, ``1h 02m``."""
    whole = int(seconds)
    hours, rest = divmod(whole, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m" if not secs else f"{minutes}m {secs:02d}s"
    return f"{secs}s"


class _Elapsed:
    """A spinner with a label and the time since it started."""

    def __init__(self, label: str) -> None:
        from rich.spinner import Spinner

        self._label = label
        self._started = time.monotonic()
        self._spinner = Spinner("dots", style="step")

    def __rich__(self) -> RenderableType:
        from rich.text import Text

        elapsed = _duration(time.monotonic() - self._started)
        self._spinner.update(text=Text(f" {self._label} {elapsed}", style="dim"))
        return self._spinner


class _TurnWait:
    """The live line under a running turn, on a terminal only; safe to stop twice."""

    def __init__(self) -> None:
        self._live: Live | None = None

    def start(self, label: str) -> None:
        from rich.live import Live

        self.stop()
        self._live = Live(
            _Elapsed(label), console=console.err, transient=True, refresh_per_second=4
        )
        self._live.start()

    def stop(self) -> None:
        if self._live is not None:
            self._live.stop()
            self._live = None


@contextmanager
def _waiting(label: str) -> Iterator[None]:
    """Show ``label`` with the elapsed time while waiting, on a terminal only."""
    if not console.err.is_terminal:
        yield
        return
    wait = _TurnWait()
    wait.start(label)
    try:
        yield
    finally:
        wait.stop()


def _load_continuation(
    directory: Path, *, conflicting: dict[str, object]
) -> tuple[ConversationResult, Path, Journal]:
    """The saved consultation in ``directory``, ready to continue."""
    from comitia.discussion.converse import ConverseError, result_from_journal
    from comitia.discussion.journal import JOURNAL_FILE, Journal, JournalError

    given = [name for name, value in conflicting.items() if value is not None]
    if given:
        console.error(
            f"--continue takes its tools, goal and folders from the journal; drop {given[0]}."
        )
        raise typer.Exit(1)
    folder = directory.resolve()
    path = folder / JOURNAL_FILE
    if not path.is_file():
        console.error(f"{folder} has no {JOURNAL_FILE} to continue from.")
        raise typer.Exit(1)
    try:
        # Locked before it is read, and held until the run ends: a second
        # process continuing the same consultation is refused.
        journal, events = Journal.reopen(path)
    except JournalError as exc:
        console.error(str(exc))
        raise typer.Exit(1) from None
    try:
        prior = result_from_journal(events)
    except ConverseError as exc:
        journal.close()
        console.error(str(exc))
        raise typer.Exit(1) from None
    if prior.answered:
        journal.close()
        console.error("That consultation already has its final answer.")
        raise typer.Exit(1)
    return prior, folder, journal


def _side_json(result: ConversationResult, participant: Participant) -> dict[str, Any]:
    """One side's tool, model and session facts for ``--json``."""
    own = [turn for turn in result.turns if turn.role is participant.role]
    return {
        "tool": participant.tool.value,
        "model": participant.model,
        "effort": participant.effort.value if participant.effort is not None else None,
        # The native session every turn after the first resumed.
        "session_id": result.sessions.get(participant.role),
        "denials": [denial for turn in own for denial in turn.denials],
    }


def _interrupted(result: ConversationResult) -> bool:
    from comitia.discussion.converse import StopReason

    return result.stop_reason is StopReason.INTERRUPTED


def _summarize(
    result: ConversationResult,
    transcript_path: Path,
    tool: AIToolID,
    project_root: Path,
    *,
    quiet: bool,
    model: str | None = None,
    effort: EffortLevel | None = None,
    allow_project_hooks: bool = False,
) -> tuple[str | None, str | None, bool]:
    """Return ``(summary, error, interrupted)``; the transcript is already written."""
    from comitia.discussion.converse import ConverseSummaryError, summarize_conversation

    label = f"Summarizing with {tool.value}…"
    if not quiet and not console.err.is_terminal:
        _stderr(f"  [step]▸[/] {label}")
    try:
        with _waiting(label) if not quiet else _nothing():
            body = summarize_conversation(
                result,
                transcript_path=transcript_path,
                tool=tool,
                working_dir=project_root,
                model=model,
                effort=effort,
                allow_project_hooks=allow_project_hooks,
            )
    except ConverseSummaryError as exc:
        console.warn(f"Summary failed: {exc}")
        return None, str(exc), False
    except KeyboardInterrupt:
        console.warn("Summary interrupted; the transcript is saved.")
        return None, "interrupted", True
    return body, None, False


@contextmanager
def _nothing() -> Iterator[None]:
    yield


def _report(
    result: ConversationResult,
    *,
    transcript_path: Path,
    events_path: Path | None = None,
    run_id: str | None = None,
    summary_path: Path | None,
    summary_body: str | None,
    summary_error: str | None,
    as_json: bool,
    answer_shown: bool = False,
    continue_dir: Path | None = None,
) -> None:
    from comitia.discussion.converse import describe_stop

    if as_json:
        _print_json(
            {
                "status": result.stop_reason.value,
                "answered": result.answered,
                "final_answer": result.final_answer,
                "outcome": describe_stop(result),
                "error": result.error,
                "rounds": result.rounds,
                "max_rounds": result.max_rounds,
                "turns": len(result.turns),
                "asker": _side_json(result, result.asker),
                "responder": _side_json(result, result.responder),
                "transcript_path": str(transcript_path),
                "events_path": str(events_path) if events_path is not None else None,
                "run_id": run_id,
                "summary_path": str(summary_path) if summary_path else None,
                "summary": summary_body,
                "summary_error": summary_error,
                "continuable": continue_dir is not None,
            }
        )
        return

    # stdout carries the result: the asker's final answer, and the summary when asked.
    answer = None if answer_shown else result.final_answer
    if answer is not None:
        print(answer)
    if summary_body is not None:
        if answer is not None:
            print()
        print(summary_body.strip())

    outcome = describe_stop(result)
    if result.answered:
        _stderr(f"  [success]✓[/] {_escape(outcome)}")
    elif result.exit_code == 1:
        _stderr(f"  [error]✗ Error:[/] {_escape(outcome)}")
    else:
        _stderr(f"  [warning]![/] {_escape(outcome)}")
    _stderr(f"[dim]      transcript: {_escape(str(transcript_path))}[/]")
    if summary_path is not None:
        _stderr(f"[dim]      summary:    {_escape(str(summary_path))}[/]")
    if continue_dir is not None:
        import shlex

        _hint(f"continue it with: comitia converse --continue {shlex.quote(str(continue_dir))}")


def _stderr(markup: str) -> None:
    # soft_wrap keeps long paths on one line so they can be copied.
    console.err.print(markup, soft_wrap=True)


def _hint(message: str) -> None:
    """A hint on stderr: stdout carries only the answer, so it can be piped."""
    # soft_wrap keeps a command or path on one line, so it can be copied.
    console.err.print(f"[hint]    {console.ARROW} {_escape(message)}[/]", soft_wrap=True)


def _escape(text: str) -> str:
    from rich.markup import escape

    return escape(text)


def _print_json(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=False))


def panel(
    name: str = typer.Argument(
        ..., help="Panel recipe name under `panels:` in .comitia.yml (or .crossby.yml)."
    ),
    goal: str | None = typer.Option(
        None, "--goal", "-g", help="What the lead should find out. Only the lead sees it."
    ),
    goal_file: Path | None = typer.Option(
        None, "--goal-file", help="Read the goal from this file instead."
    ),
    max_rounds: int | None = typer.Option(
        None, "--max-rounds", help="Most messages the lead may send (default: the recipe's)."
    ),
    output_dir: Path | None = typer.Option(
        None,
        "--output-dir",
        help="Directory for transcript.md and events.jsonl (default: .crossby/panels/<time>/).",
    ),
    as_json: bool = typer.Option(False, "--json", help="Print a JSON result object."),
    quiet: bool = typer.Option(False, "--quiet", "-q", help="Do not print messages."),
    allow_project_hooks: bool = typer.Option(
        False,
        "--allow-project-hooks",
        help="Do not warn when a read-only member's folder has hooks, which can change files.",
    ),
    path: Path = typer.Option(Path("."), "--path", help="Project root (where .comitia.yml is)."),
) -> None:
    """Let a lead agent consult a panel of read-only agents, by id, until it answers.

    The recipe in .comitia.yml (or .crossby.yml) names the lead and the members, each with its
    tool and folder. The lead ends each message with `NEXT: ASK @id …` (or
    `@all`), or `NEXT: DONE` for its final answer; addressed members answer
    in parallel, read-only, each resuming its own session, and their replies
    reach the lead together under their @ids. A member with a persona_folder
    gets it provisioned with its instructions and skills in its tool's own
    layout. Exit codes are those of `converse`.
    """
    from comitia.discussion.config import PanelsError, load_panels
    from comitia.discussion.journal import (
        JOURNAL_FILE,
        Journal,
        JournalError,
        JournalExistsError,
    )
    from comitia.discussion.panel import HumanInput, render_panel_transcript, run_panel

    root = _project_root(path)
    try:
        panels = load_panels(root)
    except PanelsError as exc:
        console.error(str(exc))
        raise typer.Exit(1) from None
    recipe = panels.recipes.get(name)
    if recipe is None:
        known = ", ".join(sorted(panels.recipes)) or "none defined"
        where = panels.source or ".comitia.yml (or .crossby.yml)"
        console.error(f"No panel named {name!r} in {where} ({known}).")
        raise typer.Exit(1)
    goal_text = _read_text_input(goal, goal_file, what="goal", hint="--goal or --goal-file")
    # Before a persona folder is provisioned: nothing happens unless it is approved.
    _approve_if_strict(root, "panel", f"Run the panel `{name}`?", as_json=as_json)
    spec = _spec(
        recipe,
        panels.root,
        goal_text,
        max_rounds=max_rounds,
        allow_project_hooks=allow_project_hooks,
    )

    started = datetime.now(tz=UTC)
    out_dir = (
        output_dir.resolve()
        if output_dir is not None
        else root / ".crossby" / "panels" / started.strftime("%Y%m%dT%H%M%S%f")
    )
    from comitia.discussion.panel_view import PanelView, show_opening

    view = (
        None
        if quiet
        else PanelView(spec, live=console.err.is_terminal, typed_here=_isatty(sys.stdin))
    )
    try:
        # Created exclusively: a second run never mixes into this journal.
        journal = Journal(
            uuid.uuid4().hex, path=out_dir / JOURNAL_FILE, sinks=[] if view is None else [view]
        )
    except JournalExistsError:
        console.error(f"{out_dir} already holds a panel; choose another --output-dir.")
        raise typer.Exit(1) from None
    except JournalError as exc:
        console.error(str(exc))
        raise typer.Exit(1) from None
    human = spec.lead.human or any(member.human for member in spec.members)
    member_ids = tuple(member.id for member in spec.members)
    transcript = out_dir / "transcript.md"

    def reply(request: Any) -> Any:
        return _terminal_reply(request, view, member_ids)

    try:
        if view is not None:
            events = str(journal.path) if journal.path is not None else None
            source = str(panels.source) if panels.source is not None else None
            show_opening(spec, transcript=str(transcript), events=events, recipe=source)
            view.start()
        result = run_panel(spec, journal=journal, inputs=HumanInput(reply) if human else None)
    finally:
        journal.close()  # delivers every queued event to the view first
        if view is not None:
            view.close()
    if journal.store_error is not None:
        console.warn(f"The event journal is incomplete: {journal.store_error}")
        result = dataclasses.replace(result, journal_error=journal.store_error)
    _write(transcript, render_panel_transcript(result))
    _report_panel(
        result,
        transcript,
        journal.path,
        journal.run_id,
        as_json=as_json,
        # In a terminal stdout and stderr share the screen, where the final
        # answer was just shown as the last message: print it only once.
        answer_shown=not quiet and sys.stdout.isatty() and console.err.is_terminal,
    )
    if result.exit_code:
        raise typer.Exit(result.exit_code)


def _spec(
    recipe: PanelConfig,
    root: Path,
    goal: str,
    *,
    max_rounds: int | None,
    allow_project_hooks: bool,
) -> PanelSpec:
    """Turn a recipe into a panel, provisioning persona folders it names."""
    from crossby.api import (
        CliBackend,
        EffortLevel,
        OwnedWorkspaceSpec,
        ProjectWorkspace,
        RestrictionChannel,
        WorkspaceError,
        provision,
    )
    from pydantic import ValidationError

    from comitia.discussion.panel import HumanBackend, Lead, Member, PanelSpec

    def backend(tool: str, model: str | None, effort: str | None, role: str) -> CliBackend:
        return CliBackend(
            tool=_headless_tool(tool, role),
            model=model,
            effort=EffortLevel(effort) if effort else None,
        )

    def text(relative: str, what: str) -> str:
        source = root / relative
        try:
            return source.read_text(encoding="utf-8")
        except OSError as exc:
            console.error(f"Cannot read {what} {source}: {exc}")
            raise typer.Exit(1) from None

    try:
        members = []
        for item in recipe.members:
            if item.human:
                members.append(Member(id=item.id, name=item.name, backend=HumanBackend()))
                continue
            assert item.tool is not None
            instructions = text(item.instructions, "instructions") if item.instructions else None
            member_backend = backend(item.tool, item.model, item.effort, f"member {item.id}")
            if item.persona_folder is not None:
                workspace: Any = provision(
                    OwnedWorkspaceSpec(
                        path=root / item.persona_folder,
                        tool=member_backend.tool,
                        instructions=instructions,
                        skills=tuple(root / skill for skill in item.skills),
                        files={key: text(value, "file") for key, value in item.files.items()},
                    )
                )
            else:
                if item.skills or item.files:
                    console.error(f"Member {item.id}: skills and files need a persona_folder.")
                    raise typer.Exit(1)
                workspace = ProjectWorkspace(
                    path=_project_root(root / item.folder, f"member {item.id}'s folder"),
                    instructions=instructions,
                )
            members.append(
                Member(id=item.id, name=item.name, backend=member_backend, workspace=workspace)
            )
        if recipe.lead.human:
            lead = Lead(backend=HumanBackend())
        else:
            assert recipe.lead.tool is not None
            lead = Lead(
                backend=backend(
                    recipe.lead.tool, recipe.lead.model, recipe.lead.effort, "the lead"
                ),
                folder=_project_root(root / recipe.lead.folder, "the lead's folder"),
            )
        return PanelSpec(
            goal=goal,
            lead=lead,
            members=tuple(members),
            visibility=recipe.visibility,
            max_rounds=max_rounds or recipe.max_rounds,
            concurrency=recipe.concurrency,
            timeout_seconds=recipe.timeout,
            turn_timeout_seconds=recipe.turn_timeout,
            require_blocked=frozenset(RestrictionChannel(c) for c in recipe.require_blocked),
            allow_project_hooks=allow_project_hooks,
            protocol_notice=text(recipe.notice, "notice") if recipe.notice else None,
            human_timeout_seconds=recipe.human_timeout,
        )
    except (ValidationError, ValueError, WorkspaceError) as exc:
        console.error(f"The panel recipe is invalid: {exc}")
        raise typer.Exit(1) from None


_TERMINAL = threading.Lock()


def _terminal_reply(
    request: Any, view: PanelView | None = None, members: tuple[str, ...] = ()
) -> Any:
    """One human seat's prompt and reply on the terminal, one seat at a time.

    A request that expires while waiting for the terminal is never prompted,
    and one that expires mid-reply stops reading and frees the terminal.
    While the person types, the panel's live line and other output wait.
    """
    while not _TERMINAL.acquire(timeout=0.2):
        if request.expired.is_set():
            return None
    try:
        if request.expired.is_set():
            return None
        # The messages this seat answers are printed above the prompt, unless
        # the view is slow to catch up; then the prompt shows them itself.
        shown = view is not None and view.wait_announced(request.request_id, timeout=2.0)
        with view.hold() if view is not None else contextlib.nullcontext():
            return _read_terminal_reply(request, message_shown=shown, members=members)
    finally:
        _TERMINAL.release()


class _StdinLines:
    """stdin, read a whole line at a time by one thread of its own.

    A seat waits on the queue, not on the stream, so it can stop the moment
    its request expires. Nothing is ever hidden from it: every line the
    stream buffered is already in the queue, unlike text left in
    ``sys.stdin``'s buffer behind a readiness check of its descriptor. A
    blocking read on a thread works the same on every platform. Lines go to
    seats in order, so piped replies are taken as given; at a terminal, lines
    typed before a prompt appeared are dropped when it does, since no one
    could have meant them for it. The reader is a daemon and never holds up exit.
    """

    def __init__(self, stream: IO[str]) -> None:
        self.stream = stream
        self.interactive = _isatty(stream)
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._closed = threading.Event()
        threading.Thread(target=self._pump, daemon=True, name="crossby-stdin").start()

    def _pump(self) -> None:
        try:
            while True:
                line = self.stream.readline()
                if line:
                    self._lines.put(line)
                    continue
                # End of input. At a terminal it ends one reply (Ctrl-D) and
                # the next prompt can read again; anywhere else it is final.
                self._lines.put(None)
                if not self.interactive:
                    break
        except (OSError, ValueError):
            pass
        self._closed.set()

    def drop_typed_ahead(self) -> None:
        if not self.interactive:
            return
        while True:
            try:
                self._lines.get_nowait()
            except queue.Empty:
                return

    def next(self, expired: threading.Event) -> str | None:
        """The next line, or ``None`` at end of input or once ``expired`` is set."""
        while not expired.is_set():
            try:
                return self._lines.get(timeout=0.1)
            except queue.Empty:
                if self._closed.is_set() and self._lines.empty():
                    return None
        return None


def _isatty(stream: IO[str]) -> bool:
    try:
        return stream.isatty()
    except (AttributeError, OSError, ValueError):
        return False


_STDIN: dict[str, _StdinLines] = {}
_STDIN_LOCK = threading.Lock()


def _stdin_lines() -> _StdinLines:
    """The reader of the current ``sys.stdin``, started on first use."""
    with _STDIN_LOCK:
        reader = _STDIN.get("current")
        if reader is None or reader.stream is not sys.stdin:
            reader = _STDIN["current"] = _StdinLines(sys.stdin)
        return reader


def _readline(request: Any) -> str | None:
    """One line of stdin, or ``None`` at end of input or once the request expired."""
    return _stdin_lines().next(request.expired)


def _read_terminal_reply(
    request: Any, *, message_shown: bool = False, members: tuple[str, ...] = ()
) -> Any:
    """A human seat's reply, read from stdin: lines up to a lone "." or end of input.

    A human lead then names the members (`@cto @founder`, `@all`) or types
    `done` for a final answer. ``message_shown`` means the messages this seat
    answers are already on screen, so the prompt points at them instead.
    """
    from comitia.discussion.panel import HumanReply

    who = "lead" if request.kind == "lead" else f"@{request.participant}"
    _stdin_lines().drop_typed_ahead()
    if request.kind == "lead" and request.message is None:
        head = "your turn: write your first message to the panel"
    elif request.kind == "lead":
        head = "your turn: the replies are above" if message_shown else "your turn. The replies:"
    else:
        head = (
            "your turn: reply to the lead's message above"
            if message_shown
            else "your turn. The lead's message:"
        )
    _stderr(f"  [step]▸[/] [bold]{_escape(who)}[/], {head}")
    if request.message and not message_shown:
        sys.stderr.write(f"\n{request.message}\n\n")
    _stderr("[dim]      End your reply with a line holding only a period (or Ctrl-D).[/]")
    lines: list[str] = []
    while (line := _readline(request)) is not None:
        if line.rstrip("\n") == ".":
            break
        lines.append(line.rstrip("\n"))
    if request.expired.is_set():
        return None
    text = "\n".join(lines).strip()
    if not text:
        return None
    if request.kind != "lead":
        return HumanReply(text)
    names = " ".join(f"@{member}" for member in members) or "@ids"
    _stderr(
        f"[dim]      Send it to whom? {_escape(names)}, @all, or done for your final answer:[/]"
    )
    target = (_readline(request) or "").strip()
    if target.lower() == "done":
        return HumanReply(text, done=True)
    return HumanReply(text, recipients=tuple(target.replace(",", " ").split()))


def _report_panel(
    result: PanelResult,
    transcript: Path,
    events: Path | None,
    run_id: str,
    *,
    as_json: bool,
    answer_shown: bool,
) -> None:
    from comitia.discussion.panel import describe_panel_stop

    outcome = describe_panel_stop(result)
    if as_json:
        _print_json(
            {
                "status": result.stop_reason.value,
                "answered": result.answered,
                "final_answer": result.final_answer,
                "outcome": outcome,
                "error": result.error,
                "dispatches": result.dispatches,
                "members": [
                    {
                        "id": member.id,
                        "tool": member.tool_name,
                        "session_id": result.sessions.get(member.id),
                        "replies": sum(1 for t in result.turns if t.sender == member.id),
                    }
                    for member in result.spec.members
                ],
                "member_failures": [
                    {"message": dispatch, "member": member, "reason": reason}
                    for dispatch, member, reason in result.member_failures
                ],
                "transcript_path": str(transcript),
                "events_path": str(events) if events is not None else None,
                "journal_error": result.journal_error,
                "run_id": run_id,
            }
        )
        return
    # stdout carries only the lead's final answer, so it can be piped.
    if result.final_answer is not None and not answer_shown:
        print(result.final_answer)
    if result.answered:
        _stderr(f"  [success]✓[/] {_escape(outcome)}")
    elif result.exit_code == 1:
        _stderr(f"  [error]✗ Error:[/] {_escape(outcome)}")
    else:
        _stderr(f"  [warning]![/] {_escape(outcome)}")
    for dispatch, member, reason in result.member_failures:
        _stderr(f"[dim]      no answer from @{member} to message {dispatch}: {_escape(reason)}[/]")
    _stderr(f"[dim]      transcript: {_escape(str(transcript))}[/]")
