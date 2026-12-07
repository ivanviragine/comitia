"""Share one metadata record per original provider attempt."""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from crossby import api

from comitia import capacity
from comitia.discussion.journal import ConversationEvent, EventType

_LOG = logging.getLogger(__name__)


def finished_attempts(events: Sequence[ConversationEvent]) -> Iterator[ConversationEvent]:
    seen: set[tuple[str, str]] = set()
    for event in events:
        if (
            event.type is not EventType.TURN_FINISHED
            or event.data.get("status") == "refused"
            or event.data.get("launched") is False
        ):
            continue
        provider_id = event.data.get("attempt_id")
        key = (
            ("provider", provider_id)
            if isinstance(provider_id, str)
            else (event.run_id, str(event.seq))
        )
        if key not in seen:
            seen.add(key)
            yield event


def record(
    *,
    attempt_id: str,
    project: Path,
    working_dir: Path | None,
    tool: api.AIToolID | str,
    model: str | None,
    effort: api.EffortLevel | str | None,
    workflow: str,
    started_at: datetime,
    finished_at: datetime,
    outcome: str,
    metrics: dict[str, Any] | None,
    source: str,
    scope: Literal["invocation", "session"] = "invocation",
    before: api.CapacityPreview | None = None,
) -> None:
    """Keep the native report and its accounting scope, including failed usage."""
    try:
        usage = None
        if metrics is not None:
            try:
                usage = api.RunUsage.model_validate(
                    {
                        **metrics,
                        "source": metrics.get("source") or source,
                        "scope": metrics.get("scope", scope),
                    }
                )
            except ValueError:
                _LOG.warning("Comitia received invalid provider usage metrics")
        attempt = api.UsageAttempt.model_validate(
            {
                "attempt_id": attempt_id,
                "app": "comitia",
                "workflow": workflow,
                "project": project.resolve(),
                "working_dir": working_dir.resolve() if working_dir is not None else None,
                "tool": tool,
                "model": model,
                "effort": effort,
                "started_at": started_at,
                "finished_at": finished_at,
                "outcome": outcome,
                "usage": usage,
            }
        )
        if (
            before is not None
            and outcome != "cancelled"
            and any(window.can_measure_account_delta for window in before.windows)
        ):
            try:
                load = capacity.Load(seat="", target=before.target, sessions=1)
                after = capacity.observations([load], estimate_runs=False)[before.target]
                charges = api.measure_capacity_charges(attempt, before, after)
                attempt = attempt.model_copy(update={"quota_charges": charges})
            except (api.UsageHistoryError, OSError, ValueError) as exc:
                _LOG.warning("Could not measure Comitia quota (%s)", type(exc).__name__)
        api.record_usage_attempt(attempt)
    except (api.UsageHistoryError, OSError, ValueError) as exc:
        _LOG.warning("Could not record Comitia usage (%s)", type(exc).__name__)


def record_imported(
    project: Path,
    events: Sequence[ConversationEvent],
    bindings: dict[str, tuple[str, str | None, str | None]],
) -> None:
    """Recover usage by origin ID, including on resume or import of a copy.

    Crossby's insert is idempotent on that ID. Replaying lets a later import
    recover a write that failed without counting any prior record again.
    """
    starts: dict[tuple[str, str | int], ConversationEvent] = {}
    finishes = {(event.run_id, event.seq) for event in finished_attempts(events)}
    for event in events:
        turn = event.data.get("turn")
        original = event.data.get("attempt_id")
        if not isinstance(turn, int):
            continue
        key = event.run_id, original if isinstance(original, str) else turn
        if event.type is EventType.TURN_STARTED:
            starts[key] = event
            continue
        event_id = event.run_id, event.seq
        if event.type is not EventType.TURN_FINISHED or event_id not in finishes:
            continue
        finishes.remove(event_id)
        started = starts.pop(key, None)
        raw = event.data.get("usage")
        role = event.data.get("role")
        fallback = bindings.get(role) if isinstance(role, str) else None
        outcome = event.data.get("status")
        if started is None or not isinstance(outcome, str):
            continue
        metrics = (
            {
                key: raw[key]
                for key in api.RunUsage.model_fields
                if key in raw and key not in {"source", "scope"}
            }
            if isinstance(raw, dict)
            else None
        )
        if metrics is None and not event.data.get("session_id") and outcome != "succeeded":
            continue
        tool = event.data.get("tool") or (fallback[0] if fallback else None)
        if not isinstance(tool, str):
            continue
        identity = hashlib.sha256(f"{event.run_id}:{event.seq}".encode()).hexdigest()
        started_at = (
            started.ts if started.ts.utcoffset() is not None else started.ts.replace(tzinfo=UTC)
        )
        finished_at = event.ts if event.ts.utcoffset() is not None else event.ts.replace(tzinfo=UTC)
        record(
            attempt_id=original if isinstance(original, str) else f"comitia:journal:{identity}",
            project=project,
            working_dir=None,
            tool=tool,
            model=fallback[1] if fallback else None,
            effort=fallback[2] if fallback else None,
            workflow=capacity.DISCUSSION_WORKFLOW,
            started_at=started_at,
            finished_at=finished_at,
            outcome=outcome,
            metrics=metrics,
            source="comitia.imported_journal",
            scope="session"
            if started.data.get("resumed")
            or (isinstance(raw, dict) and raw.get("scope") == "session")
            else "invocation",
        )
