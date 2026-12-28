import json

import pytest
from test_delphi import enforced
from test_runner import Responses

from comitia import contract, engine, recipe, runner, service


@pytest.mark.parametrize("name", ["pr-review", "pr-review-light"])
def test_review_models(project, name):
    participants = service.load(project.root, name).participants
    assert participants["correctness"].model == "gpt-6.2-sol"
    assert participants["tests"].model == "claude-sonnet-5.6"
    if name == "pr-review":
        assert participants["security"].model == "claude-opus-5.6"


@pytest.mark.parametrize("name", list(recipe.builtins()))
def test_builtin(project, name):
    for who in ("buyer", "skeptic"):
        project.write(f"personas/{who}/instructions.md", f"Speak as {who}")
    spec = service.load(project.root, name)
    assert contract.parse(contract.render(spec)) == spec
    p, i = service.check(project.root, name, spec, [project.root / "PRD.md"], preflight=enforced)
    assert not p.refusals
    if name == "message-test":
        assert all(not seat.project for seat in p.seats)
    run = engine.prepare(project.root, p, i)

    def respond(request, cancel):
        phase = request.prompt.splitlines()[0].split(" · ")[1]
        answer = {
            "dispatch": '{"final":"answer"}',
            "claims": "[]",
            "synthesis": json.dumps(
                {"issues": [], "assessment": "clean"}
                if "issues" in spec.outputs
                else {"brief": "text"}
            ),
        }.get(phase, "accepted")
        return Responses(answer)(request, cancel)

    status = runner.execute(run, ask=respond)["status"]
    if name == "human-council":
        pending = runner.report(run)["pending"]
        service.resume(
            run,
            lambda policy: "user",
            role="lead",
            preflight=enforced,
            request_id=pending["id"],
            reply='{"final":"approved"}',
        )
        status = runner.execute(run, ask=respond)["status"]
    assert status == "done", runner.report(run)
    result = runner.report(run)["outputs"]
    assert set(result) == set(spec.outputs)
    if name == "decision-debate":
        assert result["verdict"]["value"] == "accepted" and not run.findings.exists()
