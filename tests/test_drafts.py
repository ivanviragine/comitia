import pytest
from test_runner import ByRole, Responses, prepare
from test_synthesis import reply

from comitia import plan, records, runner

DRAFT = """participants:
  editor: {tool: claude}
  reader: {tool: claude}
exchange: {type: critique, reviser: editor, max_rounds: 2}
outputs:
  draft: {type: artifact, source: exchange}
"""
CHANGE = dict(base="v0", text="Revised", reason="clearer", stop=True)


def test_reviser(project):
    with pytest.raises(plan.PlanError):
        prepare(project, DRAFT)
    run = prepare(
        project,
        DRAFT.replace("editor: {tool: claude}", "editor: {human: true}"),
        material=[project.root / "PRD.md"],
    )
    script = Responses("clarify")
    assert runner.execute(run, ask=script)["status"] == "waiting"
    assert "clarify" in runner.report(run)["pending"]["prompt"]
    first_id = runner.report(run)["pending"]["id"]
    reply(run, {**CHANGE, "base": "v1"})
    assert runner.execute(run, ask=script)["status"] == "waiting"
    corrected = runner.report(run)["pending"]
    assert corrected["id"] != first_id and "Invalid reply" in corrected["notice"]
    assert corrected["turn_action"]["request_id"] == corrected["id"]
    assert "v1" not in records.Ledger(run).data["calls"]
    reply(run, CHANGE)
    assert runner.execute(run, ask=script)["status"] == "done"
    assert runner.report(run)["outputs"]["draft"]["value"] == "Revised"
    assert len(script.prompts) == 1


def test_last_version(project):
    import json

    def stop(cancel):
        cancel.set()
        return "clarify"

    run = prepare(project, DRAFT, material=[project.root / "PRD.md"])
    script = Responses(stop, json.dumps({**CHANGE, "stop": False}), "more", "bad", "bad")
    assert runner.execute(run, ask=script)["status"] == "stopped"
    run.update_state(status="starting")
    assert runner.execute(run, ask=script)["status"] == "partial"
    assert runner.report(run)["outputs"]["draft"]["refs"] == ["v1"]


def test_final_artifact_projection(project):
    import json

    text = DRAFT.replace(
        "outputs:",
        """synthesizer: {human: true, inputs: [artifact]}
outputs:
  view: {type: summary, source: synthesizer, primary: true}""",
    )
    run = prepare(project, text, material=[project.root / "PRD.md"])
    runner.execute(run, ask=Responses("clarify", json.dumps(CHANGE)))
    prompt = runner.report(run)["pending"]["prompt"]
    assert "Revised" in prompt and "Gate 1" not in prompt


def test_recheck_uses_the_last_accepted_draft_as_original(project):
    import json

    from comitia import findings

    spec = DRAFT.replace("type: artifact", "primary: true, type: artifact") + (
        "  review: {type: findings, source: participants}\n"
    )
    path = project.write("draft.md", "A draft before either revision.")
    first = prepare(project, spec, material=[path])
    change = {"base": "v0", "reason": "edit", "stop": True}
    issue = [{"title": "Which day?", "severity": "advice", "turns": ["critique-0-reader"]}]
    replies = ByRole(
        reader=Responses("Need a date", json.dumps(issue)),
        editor=Responses(json.dumps({**change, "text": "Ships next week."}), "[]"),
    )
    assert runner.execute(first, ask=replies)["status"] == "done"
    path.write_text("Add the date the team agreed on.")
    child = prepare(project, spec, material=[path], prior=first.id)
    corrected = "Ships on April 23."
    vote = {"F1": {"verdict": "fixed", "reason": "dated", "text": corrected}}
    reader = Responses("Add a date", json.dumps(vote), "[]")
    editor = Responses(json.dumps({**change, "text": corrected}), "[]")
    assert runner.execute(child, ask=ByRole(reader=reader, editor=editor))["status"] == "done"
    assert "Ships next week." in reader.prompts[1]
    item = findings.load(child).get("F1")
    assert item.first_run == first.id and item.status == "resolved"
    assert item.evidence.text == corrected
