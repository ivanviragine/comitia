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


@pytest.mark.parametrize("value", [42, {"final": "go"}, ["yes"], "\ud800"])
def test_invalid_reply_cannot_enter_the_queue(project, value):
    run = prepare(project, BASE.replace("tool: claude", "human: true"))
    assert runner.execute(run, ask=Responses())["status"] == "waiting"
    req = runner.report(run)["pending"]
    page = web.Service(project.root, can_approve=True, spawn=lambda _: pytest.fail("dispatched"))
    with pytest.raises(web.ApiError):
        page.resume(str(run.id), {"role": req["role"], "request_id": req["id"], "reply": value})
    assert runner.report(run)["pending"] == req
    assert run.read_state()["status"] == "waiting"


@pytest.mark.parametrize("value", [42, {"final": "go"}, "[" * 2000 + "]" * 2000])
def test_already_saved_bad_reply_is_correctable(project, value):
    run = prepare(project, BASE.replace("tool: claude", "human: true"))
    assert runner.execute(run, ask=Responses())["status"] == "waiting"
    ledger = records.Ledger(run)
    previous = ledger.pending_request["id"]
    ledger.data["pending"]["reply"] = value
    ledger.save()
    run.update_state(status="failed")
    service.resume(run, lambda _: "terminal")
    assert runner.execute(run, ask=Responses())["status"] == "waiting"
    req = runner.report(run)["pending"]
    assert req["id"] != previous and "Invalid reply" in req["notice"]
    service.resume(
        run, lambda _: "terminal", role=req["role"], request_id=req["id"], reply='{"final":"go"}'
    )
    assert runner.execute(run, ask=Responses())["status"] == "done"
