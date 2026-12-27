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
        '{"base":"v0","text":"second","reason":"why","stop":false}',
        "later-C",
        "later-P",
        '{"base":"v1","text":"third","reason":"done","stop":true}',
    )
    assert runner.execute(run, ask=script)["status"] == "waiting"
    assert "private-P" not in script.prompts[3]
    assert "private-C" not in script.prompts[4]
    assert "private-P" in script.prompts[2]
    prompt = runner.report(run)["pending"]["prompt"]
    for value in ["private-C", "private-P", "later-C", "later-P"]:
        assert value in prompt
