"""Run, continue and read panels and consultations on comitia's own engine.

Copied from crossby v0.71.0 (``crossby/api.py``): ``panel``,
``continue_panel``, ``read_panel``, ``read_conversation`` and their helper
``_with_journal``.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from comitia.discussion.converse import ConversationResult, ConverseError
from comitia.discussion.journal import EventSink
from comitia.discussion.panel import HumanInput, PanelError, PanelResult, PanelSpec


def panel(
    spec: PanelSpec,
    *,
    on_event: EventSink | None = None,
    events_path: Path | None = None,
    inputs: HumanInput | None = None,
    cancel: threading.Event | None = None,
) -> PanelResult:
    """Run a panel: a lead consults read-only members by id until it answers.

    ``on_event`` receives every journal event, in order, on a dispatcher
    thread (it can never slow a turn, and an exception drops it). With
    ``events_path`` the events are also appended to that JSONL file as they
    happen. Agent members are always read-only, and so is the lead with
    ``Lead(read_only=True)``; see :class:`PanelSpec`. Human seats
    (``HumanBackend``) get their replies from ``inputs``: call
    ``inputs.submit(request_id, text)`` for each ``input.requested`` event.

    Setting ``cancel`` stops the running sessions and starts no new one; the
    result's ``stop_reason`` is then ``interrupted``, with every reply already
    committed, and :func:`continue_panel` can carry on from its journal.

    A journal problem never stops the panel: the result's ``journal_error``
    says why the events file is missing or incomplete, and ``sink_errors``
    lists each ``on_event`` failure that dropped the sink.
    """
    import uuid

    from comitia.discussion.journal import Journal, JournalError, JournalExistsError
    from comitia.discussion.panel import run_panel

    try:
        # Created exclusively and locked: a panel never appends to another
        # run's journal, and a run refused before it starts leaves none behind.
        journal = Journal(
            uuid.uuid4().hex, path=events_path, sinks=[on_event] if on_event is not None else []
        )
    except JournalExistsError:
        raise PanelError(
            f"{events_path} already holds a journal; choose another events_path."
        ) from None
    except JournalError as exc:
        raise PanelError(str(exc)) from None
    try:
        result = run_panel(spec, journal=journal, inputs=inputs, cancel=cancel)
    finally:
        journal.close()
    return _with_journal(result, journal)


def continue_panel(
    spec: PanelSpec,
    events_path: Path,
    *,
    on_event: EventSink | None = None,
    inputs: HumanInput | None = None,
    cancel: threading.Event | None = None,
    added_rounds: int | None = None,
) -> PanelResult:
    """Continue a panel that stopped without a final answer, from its journal.

    ``spec`` is the panel as first run: the same seats, each with the same
    tool, model and effort, or :class:`PanelError` is raised; its limits apply
    afresh, and the lead may send up to ``added_rounds`` more messages (by
    default ``spec.max_rounds``; 0 lets it only give its final answer).
    Every seat resumes its own session, members that had not answered the
    lead's last message are asked it again, and the events are appended to
    ``events_path``, which no other process may be writing. The result holds
    the whole panel, turns from before included.
    """
    from comitia.discussion.journal import Journal, JournalError
    from comitia.discussion.panel import result_from_journal, run_panel

    try:
        journal, events = Journal.reopen(
            events_path, sinks=[on_event] if on_event is not None else []
        )
    except JournalError as exc:
        raise PanelError(str(exc)) from None
    try:
        prior = result_from_journal(spec, events)
        result = run_panel(
            spec,
            journal=journal,
            inputs=inputs,
            cancel=cancel,
            resume=prior,
            added_rounds=added_rounds,
        )
    finally:
        journal.close()
    return _with_journal(result, journal)


def read_panel(spec: PanelSpec, events_path: Path) -> PanelResult:
    """A panel's result as its journal records it, without running anything.

    ``spec`` names the panel's seats, as for :func:`continue_panel`. A panel
    that never recorded its end reads as ``interrupted``.
    """
    from comitia.discussion.journal import JournalError, read_journal
    from comitia.discussion.panel import result_from_journal

    try:
        events = read_journal(events_path)
    except JournalError as exc:
        raise PanelError(str(exc)) from None
    return result_from_journal(spec, events)


def read_conversation(events_path: Path) -> ConversationResult:
    """A ``crossby converse`` consultation as its journal records it.

    The goal, both sides with their tools, models and efforts, and every
    committed message in order; a consultation that never recorded its end
    reads as ``interrupted``. Raises :class:`ConverseError` when the file is
    not a consultation's journal.
    """
    from comitia.discussion.converse import result_from_journal
    from comitia.discussion.journal import JournalError, read_journal

    try:
        events = read_journal(events_path)
    except JournalError as exc:
        raise ConverseError(str(exc)) from None
    return result_from_journal(events)


def _with_journal(result: PanelResult, journal: Any) -> PanelResult:
    import dataclasses

    return dataclasses.replace(
        result, journal_error=journal.store_error, sink_errors=tuple(journal.sink_errors)
    )
