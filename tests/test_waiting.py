import pytest
from test_binding import DIRECT
from test_runner import Responses, prepare

from comitia import plan, runner, service


def test_reply_bound_to_request(project):
    run = prepare(project, DIRECT.replace("tool: claude", "human: true"))
    script = Responses()
    assert runner.execute(run, ask=script)["status"] == "waiting"
    pending = runner.report(run)["pending"]

    def submit(role):
        service.resume(
            run, lambda policy: "terminal", role=role, request_id=pending["id"], reply="hello"
        )

    with pytest.raises(plan.PlanError):
        submit("other")
    submit("reader")
    with pytest.raises(plan.PlanError):
        submit("reader")
    assert runner.execute(run, ask=script)["status"] == "done"
    assert runner.report(run)["outputs"]["views"]["value"][0]["value"] == "hello"
    assert not script.prompts
