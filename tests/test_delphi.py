import json

import pytest
from crossby.api import CliProvenance, PreflightReport, Restriction, RestrictionState
from test_runner import Responses

from comitia import contract, engine, records, runner, service

DELPHI = """participants:
  secret: {tool: claude}
  second: {tool: claude}
  third: {tool: claude}
exchange: {type: delphi, minimum: 2, max_rounds: 2, precision: 1}
attempts: 1
outputs:
  estimate: {source: exchange, type: aggregate, primary: true}
  record: {source: exchange, type: transcript}
"""


def enforced(request, **kwargs):
    return PreflightReport(
        provenance=CliProvenance(tool=request.backend.tool, installed_version="1.0.0"),
        restrictions=tuple(
            Restriction(channel=c, state=RestrictionState.ENFORCED) for c in request.require_blocked
        ),
        unmet=(),
    )


def build(project, text):
    p, i = service.check(
        project.root, "sample", contract.parse(text), [], goal="estimate", preflight=enforced
    )
    assert not p.refusals
    return engine.prepare(project.root, p, i)


@pytest.mark.parametrize("kind,value", [("mean", 4.0), ("median", 2.0)])
def test_feedback(project, kind, value):
    run = build(project, DELPHI.replace("minimum:", f"statistic: {kind}, minimum:"))
    script = Responses("1", "2", "9", "1.5", "2", "NaN")
    assert runner.execute(run, ask=script)["status"] == "partial"
    assert "secret" not in script.prompts[4] and '"aggregate"' in script.prompts[4]
    assert "aggregate" not in script.prompts[1]
    report = runner.report(run)
    assert "secret" not in json.dumps(report)
    assert report["outputs"]["record"]["value"][0]["value"]["value"] == value
    assert report["outputs"]["estimate"]["value"]["value"] == 1.8
    assert "secret" not in json.dumps(records.Ledger(run).snapshot()["records"])


def test_threshold(project):
    run = build(project, DELPHI)
    assert runner.execute(run, ask=Responses("1", "null", "true"))["status"] == "partial"
    assert runner.report(run)["outputs"]["estimate"]["status"] == "missing"
    assert not runner.report(run)["outputs"]["record"]["value"]


def test_human(project):
    run = build(
        project,
        DELPHI.replace("third: {tool: claude}", "third: {human: true}").replace(
            "max_rounds: 2", "max_rounds: 1"
        ),
    )
    script = Responses("99", "100")
    runner.execute(run, ask=script)
    request = runner.report(run)["pending"]
    assert "99" not in request["prompt"] and "secret" not in request["prompt"]
    service.resume(
        run,
        lambda policy: "user",
        role="third",
        request_id=request["id"],
        reply="1e101",
        preflight=enforced,
    )
    assert runner.execute(run, ask=script)["status"] == "waiting"
    corrected = runner.report(run)["pending"]
    assert corrected["id"] != request["id"] and "1e101" not in json.dumps(corrected)
    assert "estimate-1-third" not in records.Ledger(run).data["calls"]
    request = corrected
    service.resume(
        run,
        lambda policy: "user",
        role="third",
        request_id=request["id"],
        reply="1",
        preflight=enforced,
    )
    assert runner.execute(run, ask=script)["status"] == "done"


def test_missing_while_waiting(project):
    run = build(project, DELPHI.replace("third: {tool: claude}", "third: {human: true}"))
    assert runner.execute(run, ask=Responses("bad", "3"))["status"] == "waiting"
    assert "secret" not in run.report_json.read_text()


def test_tied_estimates_and_second_synthesizer_have_no_identity_markers(project):
    from test_reuse import MINUTES
    from test_runner import prepare
    from test_synthesis import reply

    run = build(project, DELPHI)
    estimates = Responses("14003", "22559", "22559", "19222", "34117", "41119")
    assert runner.execute(run, ask=estimates)["status"] == "done"
    assert "22559" in estimates.prompts[3] and "14003" not in estimates.prompts[3]
    summary = MINUTES.replace("responses", "aggregate")
    child = prepare(project, summary, goal=None, source=run.id)
    assert runner.execute(child, ask=Responses())["status"] == "waiting"
    request = runner.report(child)["pending"]["prompt"]
    assert "34117" in request
    reply(child, {"minutes": "The last median was 34117."})
    assert runner.execute(child, ask=Responses())["status"] == "done"
    for marker in ("secret", "14003", "19222", "41119"):
        assert marker not in request
        for folder in (run, child):
            for report in (folder.report_md, folder.report_json, folder.report_html):
                assert marker not in report.read_text()


@pytest.mark.parametrize("first", ["1", "null"])
def test_below_minimum_never_reveals_participation_to_synthesizer(project, first):
    spec = DELPHI.replace(
        "outputs:",
        "synthesizer: {human: true, inputs: [aggregate]}\n"
        "outputs:\n  summary: {type: summary, source: synthesizer}",
    )
    run = build(project, spec)
    assert runner.execute(run, ask=Responses(first, "null", "null"))["status"] == "partial"
    data = runner.report(run)
    assert data["pending"] is None and data["outputs"]["summary"]["status"] == "missing"
    assert not records.Ledger(run).contributed(records.verify_plan(run))
