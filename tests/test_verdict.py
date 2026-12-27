import pytest
from conftest import fake_preflight
from test_routing import PANEL
from test_runner import Responses, prepare
from test_synthesis import reply

from comitia import contract, records, runner, service

VOTE = PANEL.replace("moderate", "decide").replace(
    "transcript, source: exchange", "decision, source: lead"
)
ONE = VOTE.replace("tool: claude, authority", "participant: b, authority").replace(
    "panel", "consultation"
)


@pytest.mark.parametrize("spec", [VOTE, ONE])
def test_actual_verdict(project, spec):
    p, _ = service.check(
        project.root, "sample", contract.parse(spec), [], goal="test", preflight=fake_preflight
    )
    assert len(p.seats) == (2 if spec == ONE else 3)
    run = prepare(project, spec)
    runner.execute(run, ask=Responses('{"final":"  No.\\n"}'))
    assert runner.report(run)["outputs"]["record"]["value"] == "  No.\n"


def test_limit(project):
    with pytest.raises(ValueError, match="moderator"):
        contract.parse(ONE.replace("decide", "moderate"))
    run = prepare(project, ONE.replace("max_rounds: 2", "max_rounds: 1"))
    q = '{"to":["a"],"question":"more?"}'
    assert runner.execute(run, ask=Responses(q, "a", q, q))["status"] == "partial"
    assert runner.report(run)["outputs"]["record"]["status"] == "missing"


def test_human_lead(project):
    run = prepare(project, ONE.replace("b: {tool: claude}", "b: {human: true}"))
    runner.execute(run, ask=Responses())
    reply(run, {"final": "ship"})
    assert runner.execute(run, ask=Responses())["status"] == "done"
    assert runner.report(run)["outputs"]["record"]["value"] == "ship"


@pytest.mark.parametrize("valid", [True, False])
def test_verdict_before_extraction_and_synthesizer(project, valid):
    spec = ONE.replace(
        "outputs:",
        """attempts: 1
synthesizer: {human: true, inputs: [verdict]}
outputs:
  issues: {type: findings, source: participants}
  view: {type: recommendation, source: synthesizer, primary: true}""",
    )
    run = prepare(project, spec)
    script = Responses('{"final":"no"}', "[]")
    assert runner.execute(run, ask=script)["status"] == "waiting"
    assert '"verdict"' in script.prompts[1]
    before = records.Ledger(run).snapshot()
    reply(run, {"view": "yes"} if valid else {})
    assert runner.execute(run, ask=script)["status"] == ("done" if valid else "partial")
    assert records.Ledger(run).snapshot() == before
    out = runner.report(run)["outputs"]
    assert out["record"]["value"] == "no" and out["issues"]["value"] == []
