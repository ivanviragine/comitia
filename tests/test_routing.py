import pytest
from test_runner import Responses, prepare

from comitia import runner

PANEL = """participants:
  a: {tool: claude}
  b: {tool: claude}
lead: {tool: claude, authority: moderate}
exchange: {type: panel, visibility: private, max_rounds: 2}
outputs:
  record: {type: transcript, source: exchange}
"""


@pytest.mark.parametrize("visibility", ["shared", "private"])
def test_routing(project, visibility):
    run = prepare(project, PANEL.replace("private", visibility))
    script = Responses(
        '{"to":["a"],"question":"first?"}',
        "SECRET",
        '{"to":["b"],"question":"second?"}',
        "response",
        '{"final":"done"}',
    )
    assert runner.execute(run, ask=script)["status"] == "done"
    assert ("SECRET" in script.prompts[3]) == (visibility == "shared")
    assert len(script.prompts) == 5
    assert runner.report(run)["outputs"]["record"]["value"][-1]["value"] == "done"


def test_mixed_dispatch_rejected(project):
    r = prepare(project, PANEL)
    script = Responses('{"final":"yes","question":"ask","to":["a"]}', '{"final":"no"}')
    runner.execute(r, ask=script)
    assert "no" in r.report_md.read_text()
    assert "yes" not in r.report_md.read_text()


def test_pause_during_dispatch(project):
    run = prepare(
        project, PANEL.replace("private", "shared").replace("b: {tool: claude}", "b: {human: true}")
    )
    assert (
        runner.execute(run, ask=Responses('{"to":["a","b"],"question":"q"}', "FIRST"))["status"]
        == "waiting"
    )
    report = runner.report(run)
    assert "FIRST" not in report["pending"]["prompt"]
    assert not report["outputs"]
    assert "FIRST" not in runner.render(report)


def test_lead_closes_before_primary_responses(project):
    spec = PANEL.replace(
        "type: transcript, source: exchange", "type: responses, source: participants"
    )
    run = prepare(project, spec)
    assert runner.execute(run, ask=Responses('{"final":"done"}'))["status"] == "partial"
    report = runner.report(run)
    assert report["outputs"]["record"]["status"] == "missing"
    assert report["failures"] == ["output record"]
