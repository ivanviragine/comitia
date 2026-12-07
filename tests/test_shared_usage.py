"""Copying an imported consultation does not spend its usage twice."""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest
from crossby import api

from comitia import usage
from comitia.discussion.journal import EventType, Journal, read_journal


def test_imported_provider_failure_keeps_original_identity_and_explicit_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "usage"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "usage"))
    project = tmp_path / "project"
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    path = tmp_path / "journal.jsonl"
    journal = Journal("original", path=path)
    journal.emit(EventType.TURN_STARTED, turn=1, role="asker", tool="grok", resumed=False)
    journal.emit(
        EventType.TURN_FINISHED,
        turn=1,
        role="asker",
        tool="grok",
        status="failed",
        usage={"input_tokens": 0, "reported_cost_usd": 0},
    )
    # A continued consultation retries the same uncommitted turn number.
    journal.emit(EventType.TURN_STARTED, turn=1, role="asker", tool="grok", resumed=True)
    journal.emit(
        EventType.TURN_FINISHED,
        turn=1,
        role="asker",
        tool="grok",
        status="succeeded",
        session_id="opaque",
        usage={"input_tokens": 11},
    )
    journal.emit(EventType.TURN_STARTED, turn=3, role="asker", tool="grok")
    journal.emit(EventType.TURN_FINISHED, turn=3, role="asker", tool="grok", status="refused")
    journal.close()
    copy = path.with_name("copy.jsonl")
    copy.write_bytes(path.read_bytes())
    for source in (path, copy):
        usage.record_imported(
            project, read_journal(source), {"asker": ("grok", "composer-2.5", None)}
        )
    first, second = api.query_usage_attempts(project=project).attempts
    assert first.attempt_id != second.attempt_id
    assert first.outcome == "failed" and second.outcome == "succeeded"
    assert (
        first.usage is not None and first.usage.input_tokens == first.usage.reported_cost_usd == 0
    )
    assert first.usage.output_tokens is None and first.usage.scope == "invocation"
    assert first.started_at <= first.finished_at <= second.started_at
    assert second.usage is not None and second.usage.scope == "session"


def test_invalid_provider_metric_does_not_erase_the_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "usage"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "usage"))
    project = tmp_path / "project"
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    now = datetime.now(UTC)
    usage.record(
        attempt_id="comitia:invalid-metric",
        project=project,
        working_dir=project,
        tool="grok",
        model="composer-2.5",
        effort=None,
        workflow="comitia.review",
        started_at=now,
        finished_at=now,
        outcome="failed",
        metrics={"input_tokens": -1},
        source="fixture",
    )
    [row] = api.query_usage_attempts(project=project).attempts
    assert row.outcome == "failed" and row.usage is None
