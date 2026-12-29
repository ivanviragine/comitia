import json

from crossby import api
from test_runner import Responses, prepare

from comitia import records, runner, web


def test_attempt_provenance_survives_retry_and_is_not_projected(project):
    run = prepare(project)
    script = Responses("", "answer")

    def ask(request, cancel):
        result = script(request, cancel)
        return result.model_copy(
            update={
                "provenance": result.provenance.model_copy(
                    update={"observed_model": "ACTUAL_MODEL"}
                ),
                "usage": api.UsageReport(source="test", input_tokens=30, output_tokens=4),
                "denials": ("PRIVATE_DENIAL",),
            }
        )

    assert runner.execute(run, ask=ask)["status"] == "done"
    ledger = records.Ledger(run)
    sessions = ledger.data["calls"]["response-reader"]["sessions"]
    assert [s["attempt"] for s in sessions] == [1, 2]
    for session in sessions:
        assert session["provenance"]["observed_model"] == "ACTUAL_MODEL"
        assert session["provenance"]["installed_version"] == "1.0.0"
        assert session["duration_seconds"] == 1
        assert session["usage"]["input_tokens"] == 30
        assert session["denials"] == ["PRIVATE_DENIAL"]
    for output in [json.dumps(ledger.snapshot()), *script.prompts]:
        assert "PRIVATE_DENIAL" not in output and "ACTUAL_MODEL" not in output
    for path in (run.report_json, run.report_html, run.report_md):
        assert "ACTUAL_MODEL" in path.read_text() and "PRIVATE_DENIAL" not in path.read_text()
    summary = runner.report(run)["sessions"]
    assert summary["count"] == 2 and summary["session_seconds"] == 2
    assert summary["by_role"]["reader"]["tool_steps"] is None
    assert summary["reported_cost_usd"] is None


def test_counts_empty_claims_known_zero_and_partial_usage(project):
    from test_claims import REVIEW

    run = prepare(project, REVIEW)
    script = Responses("invalid", "[]")

    def ask(request, cancel):
        result = script(request, cancel)
        if len(script.prompts) == 1:
            return result
        return result.model_copy(
            update={"usage": api.UsageReport(source="test", tool_steps=0, reported_cost_usd=0.25)}
        )

    assert runner.execute(run, ask=ask)["status"] == "done"
    stats = runner.report(run)["sessions"]
    assert stats["by_role"]["reader"]["stated"] == 0
    assert stats["tool_steps"] == 0 and stats["step_reports"] == 1
    assert "0 tool steps (1/2 sessions)" in run.report_md.read_text()
    assert "$0.2500 reported (1/2 sessions) [Provider]" in run.report_md.read_text()
    page = web.Service(project.root, can_approve=False)
    assert page.compare(str(run.id), str(run.id))["runs"][0]["sessions"] == stats


def test_pending_turn_and_anonymous_run_withhold_usage(project):
    from test_binding import DIRECT
    from test_delphi import DELPHI, build

    human = prepare(project, DIRECT.replace("tool: claude", "human: true"))
    assert runner.execute(human, ask=Responses())["status"] == "waiting"
    assert runner.report(human)["sessions"] is None
    run = build(project, DELPHI)
    runner.execute(run, ask=Responses("1", "2", "3", "1", "2", "3"))
    assert runner.report(run)["sessions"] is None


def test_unrecorded_attempts_are_unknown_even_alongside_recorded_sessions(project):
    from test_binding import DIRECT

    spec = DIRECT.replace("exchange:", "  peer: {tool: claude}\nexchange:")
    run = prepare(project, spec)
    assert runner.execute(run, ask=Responses("ok", "ok"))["status"] == "done"
    ledger = records.Ledger(run)
    ledger.data["calls"]["response-reader"].pop("sessions")
    ledger.save()
    stats = runner.report(run)["sessions"]
    reader = stats["by_role"]["reader"]
    assert reader["count"] is None and reader["session_seconds"] is None
    assert reader["recorded_count"] == 0 and "unknown" in reader["description"]
    assert "0 sessions" not in reader["description"]
    assert stats["count"] is None and stats["session_seconds"] is None
    assert "1 recorded" in stats["description"] and stats["recorded_count"] == 1
    assert stats["by_role"]["peer"]["count"] == 1
    page = web.Service(project.root, can_approve=False)
    assert page.compare(str(run.id), str(run.id))["runs"][0]["sessions"] == stats


def test_session_counts_with_partial_retries_and_human_turns(project):
    from test_binding import DIRECT

    from comitia import service

    run = prepare(project)
    assert runner.execute(run, ask=Responses("", "ok"))["status"] == "done"
    ledger = records.Ledger(run)
    ledger.data["calls"]["response-reader"]["sessions"].pop(0)
    ledger.save()
    stats = runner.report(run)["sessions"]
    assert stats["count"] is None and stats["recorded_count"] == 1
    human = prepare(project, DIRECT.replace("tool: claude", "human: true"))
    assert runner.execute(human, ask=Responses())["status"] == "waiting"
    req = runner.report(human)["pending"]
    service.resume(human, lambda _: "terminal", role="reader", request_id=req["id"], reply="ok")
    assert runner.execute(human, ask=Responses())["status"] == "done"
    assert runner.report(human)["sessions"]["count"] == 0
