"""Resume failed work without replaying paid successes or changing older evidence."""

import pytest
from crossby import api
from test_claims import CLAIM, REVIEW
from test_delphi import build, enforced
from test_reuse import MINUTES
from test_runner import ByRole, Responses, prepare
from test_synthesis import BUNDLE, reply

from comitia import findings, plan, records, runner, service


def unavailable(request, cancel):
    limited = "peer" in request.prompt.split()[1]
    return api.AskResult(
        status=api.AskStatus.FAILED if limited else api.AskStatus.TIMED_OUT,
        error="unavailable",
        failure_reason=api.FailureReason.RATE_LIMITED if limited else None,
        duration_seconds=1,
        provenance=api.CliProvenance(tool=request.backend.tool, installed_version="1.0.0"),
        delivery="prompt",
    )


def test_retry_preserves_finding_ids_and_pinned_prior(project):
    spec = REVIEW.replace("exchange:", "  peer: {tool: claude}\nexchange:")
    docs = [project.root / "PRD.md"]
    run = prepare(project, spec, material=docs)
    ask = ByRole(reader=unavailable, peer=Responses(CLAIM))
    assert runner.execute(run, ask=ask)["status"] == "partial"
    findings.dismiss(run, "F1", "by design")
    child = prepare(project, spec, material=docs, prior=run.id)
    before = records.Ledger(run)
    service.resume(run, lambda _: "retry")
    with pytest.raises(plan.PlanError):
        service.resume(run, lambda _: "duplicate")
    child.update_state(status="stopped")
    assert not service.preview_resume(child)["refusals"]
    ask = ByRole(reader=Responses(CLAIM.replace("risk", "new blocker")))
    assert runner.execute(run, ask=ask)["status"] == "done"
    current = findings.load(run)
    assert current.get("F1").title == "risk" and current.get("F1").status == "dismissed"
    assert current.get("F2").title == "new blocker" and current.get("F2").status == "open"
    assert records.Ledger(run).snapshot(before.data["sealed"]["digest"]) == before.snapshot()
    assert not service.preview_resume(child)["refusals"]


@pytest.mark.parametrize("uses_responses", [True, False])
def test_resume_refreshes_changed_summary_and_preserves_source_child(project, uses_responses):
    spec = BUNDLE.replace("human: true", "tool: claude").replace(
        "exchange:", "  reader: {tool: claude}\n  peer: {tool: claude}\nexchange:"
    )
    if not uses_responses:
        spec = spec.replace("[responses]", "[goal]")
    run = build(project, spec)
    result = '{"choice":"yes","minutes":"ready","steps":"ship"}'
    writer = Responses(result, result.replace("ready", "revised"))
    ask = ByRole(
        analyst=Responses("paid success"), peer=unavailable, reader=unavailable, synthesizer=writer
    )
    assert runner.execute(run, ask=ask)["status"] == "partial"
    child = prepare(project, MINUTES, source=run.id, goal=None)
    assert runner.execute(child, ask=Responses())["status"] == "waiting"
    before = records.Ledger(run)
    preview = service.preview_resume(run, preflight=enforced)
    assert preview["max_sessions"] == (6 if uses_responses else 4)
    assert "response-analyst" in preview["kept"]
    service.resume(run, lambda _: "retry", preflight=enforced)
    if uses_responses:
        active = records.Ledger(run)
        active.data["pending"] = {"id": "new", "reply": "queued"}
        active.save()
        assert not service.preview_resume(child)["refusals"]
        active.data["pending"] = None
        active.save()
    retry = ByRole(
        reader=Responses("fresh input"), peer=Responses("new answer"), synthesizer=writer
    )
    assert runner.execute(run, ask=retry)["status"] == "done"
    calls = records.Ledger(run).data["calls"]
    assert calls["response-analyst"] == before.data["calls"]["response-analyst"]
    assert len(calls["response-peer"]["sessions"]) == calls["response-reader"]["attempts"] == 2
    assert len(writer.prompts) == (2 if uses_responses else 1)
    if uses_responses:
        assert "fresh input" in writer.prompts[-1]
    assert "fresh input" not in runner.report(child)["pending"]["prompt"]
    reply(child, {"minutes": "original account"})
    assert runner.execute(child, ask=Responses())["status"] == "partial"


def test_retry_fills_an_empty_review_without_replacing_old_coverage(project):
    run = prepare(project, REVIEW + "attempts: 1\n")
    assert runner.execute(run, ask=unavailable)["status"] == "partial"
    original = records.Ledger(run)
    assert not original.reusable
    service.resume(run, lambda _: "retry")
    assert runner.execute(run, ask=Responses("[]"))["status"] == "done"
    current = records.Ledger(run)
    assert current.reusable
    assert original.data["sealed"]["digest"] != current.data["sealed"]["digest"]
    assert current.generation(original.data["sealed"]["digest"])[1:] == (False, True)


def test_withdrawn_provisional_id_is_never_given_to_another_reviewer(project):
    spec = REVIEW.replace("exchange:", "  peer: {tool: claude}\nexchange:") + "attempts: 1\n"
    run = prepare(project, spec)
    broken = CLAIM[:-1] + ",{}]"
    first = ByRole(reader=Responses(broken), peer=unavailable)
    assert runner.execute(run, ask=first)["status"] == "partial"
    findings.dismiss(run, "F1", "obsolete")
    service.resume(run, lambda _: "retry")
    second = ByRole(reader=Responses("[]"), peer=unavailable)
    assert runner.execute(run, ask=second)["status"] == "partial"
    service.resume(run, lambda _: "retry")
    assert runner.execute(run, ask=ByRole(peer=Responses(CLAIM)))["status"] == "done"
    [new] = findings.load(run).findings
    assert new.id == "F2" and new.status == "open"


def test_retry_refreshes_panel_verdict_without_asking_again(project):
    from test_routing import PANEL

    run = prepare(project, PANEL)
    first = ByRole(
        lead=Responses('{"to":["a"],"question":"input?"}', '{"final":"old"}'),
        a=unavailable,
    )
    assert runner.execute(run, ask=first)["status"] == "partial"
    assert service.preview_resume(run)["todo"] == ["reply-0-a", "lead-1"]
    service.resume(run, lambda _: "retry")
    lead = Responses('{"final":"revised"}')
    assert runner.execute(run, ask=ByRole(lead=lead, a=Responses("restored")))["status"] == "done"
    assert "restored" in lead.prompts[0]
    calls = records.Ledger(run).data["calls"]
    assert calls["lead-0"]["attempts"] == 1 and calls["lead-1"]["attempts"] == 2
    assert calls["lead-1"]["value"] == {"final": "revised"}


def test_failed_refresh_keeps_the_lead_on_its_closing_decision(project):
    from test_routing import PANEL

    run = prepare(project, PANEL + "attempts: 1\n")
    first = ByRole(
        lead=Responses('{"to":["a"],"question":"input?"}', '{"final":"old"}'),
        a=unavailable,
    )
    assert runner.execute(run, ask=first)["status"] == "partial"
    service.resume(run, lambda _: "retry")
    second = ByRole(lead=unavailable, a=Responses("restored"))
    assert runner.execute(run, ask=second)["status"] == "partial"
    assert service.preview_resume(run)["todo"] == ["lead-1"]
    service.resume(run, lambda _: "retry")
    lead = Responses('{"final":"revised"}')
    assert runner.execute(run, ask=ByRole(lead=lead))["status"] == "done"
    assert 'or {"question"' not in lead.prompts[0]


def test_independent_claims_refresh_only_for_the_restored_speaker(project):
    spec = REVIEW + "  answers: {type: responses, source: participants, primary: true}\n"
    spec += "attempts: 1\n"
    run = prepare(project, spec)
    replies = iter([unavailable, Responses("[]")])
    assert runner.execute(run, ask=lambda *a, **kw: next(replies)(*a, **kw))["status"] == "partial"
    assert service.preview_resume(run)["todo"] == ["response-reader", "claims-reader"]
    service.resume(run, lambda _: "retry")
    retry = Responses("restored", CLAIM)
    assert runner.execute(run, ask=retry)["status"] == "done"
    assert "restored" in retry.prompts[1]
    assert findings.load(run).get("F1").title == "risk"
