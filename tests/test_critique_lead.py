import json

import pytest
from test_runner import Responses, prepare

from comitia import plan, records, runner


def test_private_critique_goes_to_reviser_and_lead_only(project):
    spec = """participants:
  critic: {tool: claude}
  peer: {tool: claude}
  editor: {tool: claude}
lead: {human: true, authority: decide}
exchange: {type: critique, reviser: editor, max_rounds: 2}
outputs:
  verdict: {type: decision, source: lead}
"""
    run = prepare(project, spec, material=[project.root / "PRD.md"])
    assert "also receives private critiques" in plan.render(records.verify(run)[0])
    script = Responses(
        "private-C",
        "private-P",
        '{"base":"v0","text":"second","reason":"because private-C and private-P","stop":false}',
        "later-C",
        "later-P",
        '{"base":"v1","text":"third","reason":"done","stop":true}',
    )
    assert runner.execute(run, ask=script)["status"] == "waiting"
    assert "private-P" not in script.prompts[3]
    assert "private-C" not in script.prompts[4]
    assert "private-P" in script.prompts[2]
    assert "because private-C and private-P" in script.prompts[5]
    request = runner.report(run)["pending"]
    prompt = request["prompt"]
    assert "because private-C and private-P" in prompt
    for value in ["private-C", "private-P", "later-C", "later-P"]:
        assert value in prompt
    for export in [run.report_html, run.report_md, run.report_json]:
        saved = export.read_text(encoding="utf-8")
        assert "private-C" not in saved and request["id"] not in saved
    assert runner.write(run)["pending"] == request


@pytest.mark.parametrize("visibility", ["private", "shared"])
def test_human_critic_sees_the_draft_but_only_shared_reasons(project, visibility):
    from test_synthesis import reply

    spec = f"""participants:
  critic: {{tool: claude}}
  peer: {{human: true}}
  editor: {{tool: claude}}
exchange: {{type: critique, reviser: editor, max_rounds: 2, visibility: {visibility}}}
outputs:
  draft: {{type: artifact, source: exchange}}
"""
    run = prepare(project, spec, material=[project.root / "PRD.md"])
    script = Responses(
        "critic-marker",
        '{"base":"v0","text":"new draft","reason":"quoted critic-marker","stop":false}',
        "next comment",
    )
    assert runner.execute(run, ask=script)["status"] == "waiting"
    reply(run, "first comment")
    assert runner.execute(run, ask=script)["status"] == "waiting"
    pending = runner.report(run)["pending"]["prompt"]
    assert "new draft" in pending
    assert ("quoted critic-marker" in pending) == (visibility == "shared")
    assert ("critic-marker" in pending) == (visibility == "shared")


@pytest.mark.parametrize("queued", [False, True])
def test_private_critic_request_saved_before_upgrade(project, queued):
    from test_drafts import CHANGE, DRAFT
    from test_synthesis import reply

    from comitia import store, visibility

    spec = DRAFT.replace("reader: {tool: claude}", "reader: {human: true}")
    run = prepare(project, spec, material=[project.root / "PRD.md"])
    script = Responses(
        json.dumps({**CHANGE, "stop": False}),
        json.dumps({**CHANGE, "base": "v1"}),
    )
    assert runner.execute(run, ask=script)["status"] == "waiting"
    reply(run, "first critique")
    assert runner.execute(run, ask=script)["status"] == "waiting"
    request = runner.report(run)["pending"]
    if queued:
        reply(run, "second critique")
    # Recreate the old worker's expanded prompt on disk, including a
    # rationale that should never reach the waiting critic.
    ledger = records.Ledger(run)
    header, sep, raw = request["prompt"].rpartition(visibility.EVIDENCE_HEADER)
    rows = json.loads(raw)
    rows.append(
        dict(id="reason-v1", role="editor", kind="revision", value={"reason": "private-marker"})
    )
    ledger.data["pending"]["prompt"] = header + sep + json.dumps(rows, ensure_ascii=False)
    ledger.save()
    assert "private-marker" in store.read_json(ledger.path)["pending"]["prompt"]
    run.report_html.write_text("old report with private-marker", encoding="utf-8")
    current = runner.report(run)
    assert current["html"] is None and str(run.report_html) not in runner.render(current)
    if not queued:
        assert current["pending"] == request
        reply(run, "second critique")
    assert runner.execute(run, ask=script)["status"] == "done"
    assert len(script.prompts) == 2
    assert runner.report(run)["html"] == str(run.report_html)
    assert "private-marker" not in run.report_html.read_text(encoding="utf-8")


@pytest.mark.parametrize("changed", [False, True])
def test_pending_synthesis_preserves_a_previously_sealed_critique(project, changed):
    from test_drafts import CHANGE, DRAFT
    from test_synthesis import reply

    spec = DRAFT.replace(
        "outputs:",
        """synthesizer: {human: true, inputs: [artifact]}
outputs:
  view: {type: summary, source: synthesizer, primary: true}""",
    )
    run = prepare(project, spec, material=[project.root / "PRD.md"])
    script = Responses("clarify", json.dumps(CHANGE))
    assert runner.execute(run, ask=script)["status"] == "waiting"
    ledger = records.Ledger(run)
    sealed = ledger.data["sealed"]
    reason = next(r for r in sealed["body"]["records"] if r["kind"] == "revision")
    assert reason["audience"] == ["editor"]
    # Write the exact legacy audience and digest. Even a correctly digested
    # change to anything else must not be treated as a compatible seal.
    reason["audience"] = None
    if changed:
        reason["value"]["reason"] = "different"
    sealed["digest"] = records.digest(sealed["body"])
    ledger.save()
    reply(run, {"view": "Reviewed"})
    state = runner.execute(run, ask=script)
    assert state["status"] == ("failed" if changed else "done")
    assert records.Ledger(run).data["sealed"] == sealed
    assert len(script.prompts) == 2
