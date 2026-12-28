import pytest
from test_runner import Responses, prepare

from comitia import runner, service

DEBATE = """participants:
  left: {tool: claude, stance: adopt}
  right: {tool: claude, stance: reject}
exchange: {type: debate, visibility: shared}
outputs:
  log: {type: transcript, source: exchange}
"""


@pytest.mark.parametrize("visibility", ["shared", "private"])
def test_round_access(project, visibility):
    run = prepare(project, DEBATE.replace("shared", visibility))
    script = Responses("FIRST", "SECOND", "A", "B", "C", "D")
    assert runner.execute(run, ask=script)["status"] == "done"
    assert "FIRST" not in script.prompts[1]
    assert ("SECOND" in script.prompts[2]) == (visibility == "shared")
    assert "adopt" in script.prompts[4] and "closing" in script.prompts[4]
    assert len(runner.report(run)["outputs"]["log"]["value"]) == 6


def test_lead(project):
    run = prepare(
        project,
        DEBATE.replace(
            "outputs:",
            """lead: {human: true, authority: decide}
outputs:
  verdict: {type: decision, source: lead, primary: true}""",
        ),
    )
    script = Responses(*"abcdef")
    runner.execute(run, ask=script)
    pending = runner.report(run)["pending"]
    service.resume(run, lambda p: "user", role="lead", request_id=pending["id"], reply="yes")
    assert runner.execute(run, ask=script)["status"] == "done"
    assert runner.report(run)["outputs"]["verdict"]["value"] == "yes"


def test_mid_round(project):
    def stop(cancel):
        cancel.set()
        return "saved"

    run = prepare(project, DEBATE.replace("debate", "discussion, max_rounds: 2"))
    script = Responses(stop, "second", "third", "last")
    assert runner.execute(run, ask=script)["status"] == "stopped"
    run.update_state(status="starting")
    assert runner.execute(run, ask=script)["status"] == "done"
    assert len(script.prompts) == 4


def test_no_closing_claims_from_rebuttal(project):
    run = prepare(
        project,
        DEBATE.replace(
            "type: transcript, source: exchange", "type: findings, source: participants"
        ),
    )
    script = Responses("a", "b", "c", "d", "", "", "closing", "[]")
    assert runner.execute(run, ask=script)["status"] == "partial"
    assert "claims-left" in runner.report(run)["failures"]
    assert not script.answers


def test_stance_only_belongs_to_a_speaker():
    from comitia import contract

    for mode in ("independent", "delphi"):
        with pytest.raises(ValueError, match="stance is only for discussion and debate speakers"):
            contract.parse(DEBATE.replace("type: debate", f"type: {mode}"))
    led = DEBATE.replace("type: debate", "type: discussion").replace(
        "outputs:", "lead: {participant: left, authority: decide}\noutputs:"
    )
    with pytest.raises(ValueError, match="left: stance"):
        contract.parse(led)
    with pytest.raises(ValueError, match="stance must contain"):
        contract.parse(DEBATE.replace("stance: adopt", 'stance: " "'))
    assert contract.parse(DEBATE.replace("type: debate", "type: discussion"))
    with pytest.raises(ValueError, match="stance must contain"):
        contract.Synthesizer.model_validate({"tool": "claude", "stance": ""})
    changed = contract.parse(DEBATE.replace("stance: adopt", "stance: wait"))
    assert contract.parse(DEBATE).effective_roles != changed.effective_roles


def _saved_with_unused_stance(run, who):
    from comitia import plan, records, store

    old = records.verify_plan(run)
    old.spec.participants[who] = old.spec.participants[who].model_copy(update={"stance": "unused"})
    old.recipe_sha = store.sha256(old.spec.model_dump_json().encode())
    old.plan_id = plan._hash(old)
    store.write_json(run.plan, old.dump())
    return old


def test_earlier_plan_with_unused_stance_remains_readable(project):
    from conftest import fake_preflight
    from test_claims import CLAIM, REVIEW

    from comitia import plan, records

    material = project.write("design.md", "Test material")
    run = prepare(project, REVIEW, material=[material])
    old = _saved_with_unused_stance(run, "reader")
    verified, inputs = records.verify(run)
    assert verified.plan_id == old.plan_id
    assert not plan.recheck(verified, inputs, preflight=fake_preflight, resuming=True).refusals
    assert runner.execute(run, ask=Responses(CLAIM))["status"] == "done"
    assert runner.report(run)["outputs"]["views"]["status"] == "available"
    for prior in ("last", run.id):
        next_run = prepare(project, REVIEW, prior=prior, material=[material])
        assert records.verify_plan(next_run).prior == run.id
    assert records.verify_plan(run).dump() == old.dump()


def test_prior_keeps_the_original_lead_after_unused_stance_removed(project):
    from comitia import plan, records

    text = """participants:
  a: {tool: claude}
  b: {tool: claude}
lead: {participant: a, authority: moderate}
exchange: {type: discussion, max_rounds: 1, visibility: shared}
outputs:
  views: {source: participants, type: findings}
"""
    doc = project.write("notes.md", "Review this")
    run = prepare(project, text, material=[doc])
    _saved_with_unused_stance(run, "a")
    assert runner.execute(run, ask=Responses("answer", "closing", "[]", "[]"))["status"] == "done"
    assert records.verify_plan(prepare(project, text, prior="last", material=[doc])).prior == run.id
    for prior in (run.id, "last"):
        with pytest.raises(plan.PlanError):
            prepare(
                project,
                text.replace("participant: a", "participant: b"),
                material=[doc],
                prior=prior,
            )
