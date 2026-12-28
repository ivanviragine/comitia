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
    prompt = runner.report(run)["pending"]["prompt"]
    assert "because private-C and private-P" in prompt
    for value in ["private-C", "private-P", "later-C", "later-P"]:
        assert value in prompt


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
