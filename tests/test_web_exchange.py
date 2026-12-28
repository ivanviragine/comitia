import json

import pytest
from test_delphi import DELPHI, build
from test_routing import PANEL
from test_runner import Responses, prepare

from comitia import recipe, records, runner, web


@pytest.mark.parametrize("case", ["shared", "private", "synthesis", "damaged", "pending"])
def test_shared_snapshot(project, case):
    text = recipe.builtins()["discussion"]
    if case == "private":
        text = text.replace("shared", "private")
    if case == "synthesis":
        text = text.replace(
            "outputs:",
            "synthesizer: {human: true, inputs: [goal]}\noutputs:\n"
            "  summary: {type: summary, source: synthesizer, primary: true}",
        )
    run = prepare(project, text)
    run.update_state(status="stopped")
    ledger = records.Ledger(run)
    ledger.begin("round-1-operations", "operations", "discussion", 2)
    ledger.finish("round-1-operations", value="TURN")
    ledger.begin("round-1-support", "support", "discussion", 2)
    ledger.begin("unexpected", "operations", "discussion", 2)
    ledger.finish("unexpected", value="PRIVATE")
    if case == "damaged":
        ledger.data["calls"]["round-1-operations"]["role"] = "unknown"
    if case == "pending":
        ledger.data["pending"] = dict(
            id="id",
            key="r",
            role="human",
            phase="response",
            prompt="go",
            expires=1,
            reply="PRIVATE",
        )
    ledger.save()
    data = web.Service(project.root, can_approve=False).run(str(run.id))
    if case == "shared":
        assert data["turns"] == [
            dict(
                id="round-1-operations",
                role="operations",
                phase="discussion",
                round=1,
                value="TURN",
            )
        ]
    else:
        assert not data.get("turns")
    assert "PRIVATE" not in json.dumps(data)


def test_panel_feed_only_named_targets(project):
    run = prepare(project, PANEL.replace("private", "shared"))
    run.update_state(status="stopped")
    ledger = records.Ledger(run)
    for key, who, phase, value in [
        ("lead-0", "lead", "dispatch", dict(to=["a"], question="Ask @b?")),
        ("reply-0-a", "a", "reply", "yes"),
        ("reply-0-b", "b", "reply", "PRIVATE"),
    ]:
        ledger.begin(key, who, phase, 1)
        ledger.finish(key, value=value)
    result = web.Service(project.root, can_approve=False).run(str(run.id))
    assert [t["value"] for t in result["turns"]] == ["Ask @b?", "yes"]


def test_delphi_action_is_private(project):
    run = build(project, DELPHI.replace("third: {tool: claude}", "third: {human: true}"))
    runner.execute(run, ask=Responses("9372", "9512"))
    data = web.Service(project.root, can_approve=False).run(str(run.id))
    action = data["pending"]["turn_action"]
    assert action["kind"] == "estimate" and not action["allow_client_draft"]
    assert "secret" not in json.dumps(data) and "9372" not in json.dumps(action)


def test_actual_stopped_discussion(project):
    run = prepare(project, recipe.builtins()["discussion"])

    def stop(cancel):
        cancel.set()
        return "first"

    assert runner.execute(run, ask=Responses(stop))["status"] == "stopped"
    page = web.Service(project.root, can_approve=True)
    data = page.run(str(run.id))
    assert not data["outputs"] and [t["value"] for t in data["turns"]] == ["first"]
    for status in ("failed", "starting"):
        run.update_state(status=status)
        assert [t["value"] for t in page.run(str(run.id))["turns"]] == ["first"]
    assert runner.execute(run, ask=Responses("2", "3", "4"))["status"] == "done"
    data = page.run(str(run.id))
    assert not data.get("turns") and len(data["outputs"]["conversation"]["value"]) == 4
