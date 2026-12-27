import pytest
from test_contract import BASE
from test_runner import Responses, prepare

from comitia import plan, records, runner, service, web


def test_malformed_chair_answers_are_correctable(project):
    run = prepare(project, BASE.replace("tool: claude", "human: true"))
    assert runner.execute(run, ask=Responses())["status"] == "waiting"
    page = web.Service(project.root, can_approve=False)

    def submit(request, value):
        service.resume(
            run, lambda _: "user", role=request["role"], request_id=request["id"], reply=value
        )

    for text in ["prose", "{}", '{"final":""}', r'{"final":"\ud800"}']:
        pending = runner.report(run)["pending"]
        submit(pending, text)
        assert runner.execute(run, ask=Responses())["status"] == "waiting"
        new = page.run(str(run.id))["pending"]
        assert new["prompt"] == pending["prompt"]
        assert "Invalid reply" in new["notice"] and "Invalid reply" in run.report_md.read_text()
        assert not records.Ledger(run).data["calls"]
        with pytest.raises(plan.PlanError, match="Stale"):
            submit(pending, text)
    submit(new, '{"final":"go"}')
    assert runner.execute(run, ask=Responses())["status"] == "done"
    assert runner.report(run)["outputs"]["result"]["value"] == "go"
