import pytest
from test_runner import Responses, prepare
from test_synthesis import reply

from comitia import contract, runner

SPEC = """participants:
  reader: {tool: claude}
exchange: {type: independent}
synthesizer: {human: true, inputs: [responses]}
outputs:
  plan: {type: plan, source: synthesizer}
  choices: {type: comparison, source: synthesizer}
  memo: {type: document, source: synthesizer, template: 'Memo $body'}
  details:
    type: custom
    primary: true
    source: synthesizer
    fields: {who: string, count: integer}
    template: '$who has $count tasks'
"""


@pytest.mark.parametrize("token", ["${who.name}", "$other", "$", "$count"])
def test_bad_template(token):
    with pytest.raises(ValueError):
        contract.parse(SPEC.replace("$who", token))


def test_typed_bundle(project):
    run = prepare(project, SPEC)
    script = Responses("do work")
    runner.execute(run, ask=script)
    data = dict(
        plan="build", choices="better", memo="report", details=dict(who="<script>", count=True)
    )
    reply(run, data)
    assert runner.execute(run, ask=script)["status"] == "waiting"
    data["details"]["count"] = 2
    reply(run, data)
    assert runner.execute(run, ask=script)["status"] == "done"
    run.report_md.write_text("lost")
    assert runner.write(run)["outputs"]["details"]["value"] == data["details"]
    assert "<script> has 2 tasks" in run.report_md.read_text()
    assert "Memo report" in run.report_html.read_text()
    assert "<script>" not in run.report_html.read_text()
    assert len(script.prompts) == 1
