"""Report and account for provider attempts once, even on retry and resume."""

import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest
from crossby import api
from test_runner import Responses, prepare

from comitia import records, runner, usage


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


def test_retry_and_zero_metrics_recorded_once(project):
    subprocess.run(["git", "init", "-q", str(project.root)], check=True)
    run = prepare(project)
    script = Responses("", "done")
    reports = [
        api.UsageReport(
            source="test",
            input_tokens=100,
            reported_cost_usd=1.25,
            cached_tokens=90,
            details=api.UsageDetails(cache_creation_tokens=5),
        ),
        api.UsageReport(source="test", input_tokens=200, output_tokens=0),
    ]

    def ask(request, cancel):
        assert request.usage_details is True
        result = script(request, cancel)
        return result.model_copy(update={"usage": reports.pop(0)})

    assert runner.execute(run, ask=ask)["status"] == "done"
    for _ in range(2):
        data = runner.report(run)
        counts = data["sessions"]["tokens_by_tool"]["claude"]
        assert counts["input_tokens"] == 300
        assert counts["output_tokens"] == 0
        assert counts["cached_tokens"] == 90
        assert counts["total_tokens"] is None
        assert counts["reported_turns"] == {
            "input_tokens": 2,
            "cached_tokens": 1,
            "output_tokens": 1,
        }
    assert "Reported tokens · claude" in run.report_html.read_text()
    attempts = api.query_usage_attempts(project=project.root).attempts
    sessions = records.Ledger(run).data["calls"]["response-reader"]["sessions"]
    from comitia import integration

    info = integration.projection(run, data)["insights_v1"]
    assert info["unsuccessful"]["amount"] == "1.25"
    assert info["retries"]["returned"] == 1
    assert info["retries"]["amount"] is None
    assert info["phases"]["response"]["returned"] == 2
    assert len(attempts) == len(sessions) == 2
    assert {s["attempt_id"] for s in sessions} == {row.attempt_id for row in attempts}
    assert {row.usage.input_tokens for row in attempts} == {100, 200}
    enriched = api.query_usage_attempts(project=project.root, include_details=True)
    [detail] = [a.usage.details for a in enriched.attempts if a.usage.details]
    assert detail.cache_creation_tokens == 5


def test_failed_usage_record_and_no_cumulative_double_count(project):
    subprocess.run(["git", "init", "-q", str(project.root)], check=True)
    run = prepare(project)
    script = Responses("failed", "ok")

    def ask(request, cancel):
        result = script(request, cancel)
        if len(script.prompts) == 1:
            return result.model_copy(
                update={
                    "status": api.AskStatus.FAILED,
                    "output": None,
                    "usage": api.UsageReport(source="test", input_tokens=0),
                }
            )
        return result.model_copy(
            update={
                "usage": api.UsageReport(source="test", input_tokens=50),
            }
        )

    assert runner.execute(run, ask=ask)["status"] == "done"
    # A cumulative record from an older session log cannot be added to
    # invocation totals. Current Crossby ask reports are invocation-scoped.
    ledger = records.Ledger(run)
    ledger.data["calls"]["response-reader"]["sessions"][1]["usage"]["scope"] = "session"
    ledger.save()
    counts = runner.report(run)["sessions"]["tokens_by_tool"]["claude"]
    assert counts["turns"] == 2 and counts["reported_turns"] == {"input_tokens": 1}
    assert counts["input_tokens"] == 0
    attempts = api.query_usage_attempts(project=project.root).attempts
    assert {row.outcome for row in attempts} == {"failed", "succeeded"}
    assert {row.usage.scope for row in attempts} == {"invocation"}


def test_usage_history_failure_does_not_lose_the_response(project, monkeypatch):
    def broken(attempt):
        raise OSError("read-only history")

    monkeypatch.setattr(api, "record_usage_attempt", broken)
    run = prepare(project)
    assert runner.execute(run, ask=Responses("still here"))["status"] == "done"


def test_delphi_usage_omits_private_role_paths(project, monkeypatch):
    from test_delphi import DELPHI, build

    attempts = []
    monkeypatch.setattr(api, "record_usage_attempt", attempts.append)
    run = build(project, DELPHI)
    assert runner.execute(run, ask=Responses("1", "2", "3", "1", "2", "3"))["status"] == "done"
    from comitia.integration import projection

    assert attempts == []
    assert projection(run, runner.report(run), members=True) == {
        "usage_summary_v1": {"withheld": True}
    }
    assert runner.report(run)["sessions"] is None
