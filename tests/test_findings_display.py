import json

from test_claims import REVIEW
from test_runner import Responses, prepare

from comitia import runner


def test_readable_findings_in_text_and_html(project):
    run = prepare(project, REVIEW.replace("tool: claude", "tool: claude, model: demo"))
    issue = dict(title="broken", severity="blocker", detail="<example>")
    runner.execute(run, ask=Responses(json.dumps([issue])))
    for text in [
        runner.render(runner.report(run)),
        run.report_md.read_text(),
        run.report_html.read_text(),
    ]:
        assert "reader (participant) · claude · demo" in text
        assert "F1 · broken" in text and "blocker · open · reader" in text
        assert "example" in text and "raised_by" not in text
    assert "&lt;example&gt;" in run.report_html.read_text()
    assert runner.report(run)["outputs"]["views"]["value"][0]["raised_by"] == ["reader"]
