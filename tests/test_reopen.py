"""An author can take back a close or a dismissal. Verified evidence is not theirs to undo."""

import json

import pytest
from test_claims import CLAIM, REVIEW
from test_recheck import original
from test_runner import Responses, prepare
from typer.testing import CliRunner

from comitia import commands, control, recipe, runner, web
from comitia import findings as fd

OPEN = '{"F1":{"verdict":"open","reason":"again","matches":[1]}}'


@pytest.mark.parametrize("decide", [fd.dismiss, fd.close])
def test_reopen_restores_the_finding_and_keeps_its_history(project, decide):
    _, run = original(project)
    fd.note(run, "F1", "looking into it")
    decide(run, "F1", "by mistake")
    with pytest.raises(fd.FindingError):
        fd.dismiss(run, "F1")
    finding = fd.reopen(run, "f1")
    assert (finding.status, finding.dismissal, finding.closure) == ("open", None, None)
    assert [n.text for n in finding.notes] == ["looking into it"]
    assert [e.note for e in finding.history][-1] == fd.REOPENED
    assert control.counts(fd.load(run), None) == {"open": 1, "dismissed": 0}
    # The decision can be made again, and only a decision can be taken back.
    with pytest.raises(fd.FindingError, match="only a closed or dismissed"):
        fd.reopen(run, "F1")
    assert decide(run, "F1").status != "open"


def test_reopening_ends_a_carried_dismissal(project):
    path, first = original(project)
    fd.dismiss(first, "F1", "intentional")
    second = prepare(project, REVIEW, material=[path], prior=first.id)
    assert runner.execute(second, ask=Responses(CLAIM, OPEN))["status"] == "done"
    assert fd.load(second).get("F1").status == "dismissed"
    assert fd.reopen(second, "F1").status == "open"
    third = prepare(project, REVIEW, material=[path], prior=second.id)
    assert runner.execute(third, ask=Responses(CLAIM, OPEN))["status"] == "done"
    assert fd.load(third).get("F1").status == "open"
    assert fd.load(first).get("F1").status == "dismissed"


@pytest.mark.parametrize("decide", [fd.dismiss, fd.close])
def test_reopening_reaches_a_recheck_that_is_already_running(project, decide):
    path, first = original(project)
    decide(first, "F1", "intentional")
    second = prepare(project, REVIEW, material=[path], prior=first.id)
    fd.reopen(first, "F1")
    assert runner.execute(second, ask=Responses("[]", OPEN))["status"] == "done"
    assert fd.load(second).get("F1").status == "open"


def test_a_verified_resolution_stays(project):
    path, first = original(project)
    path.write_text("check every access request")
    second = prepare(project, REVIEW, material=[path], prior=first.id)
    vote = {"F1": {"verdict": "fixed", "reason": "changed", "text": path.read_text()}}
    assert runner.execute(second, ask=Responses("[]", json.dumps(vote)))["status"] == "done"
    with pytest.raises(fd.FindingError, match="only a closed or dismissed"):
        fd.reopen(second, "F1")


@pytest.mark.parametrize("decide", [fd.dismiss, fd.close])
@pytest.mark.parametrize("grouped", [False, True])
def test_reused_claims_follow_a_reopening(project, grouped, decide):
    path, first = original(project)
    decide(first, "F1", "intentional")
    # The sealed claim of this recheck already carries that decision.
    source = prepare(project, REVIEW + "reuse_inputs: [claims]\n", material=[path], prior=first.id)
    assert runner.execute(source, ask=Responses(CLAIM, OPEN))["status"] == "done"
    fd.reopen(source, "F1")
    spec = """participants: {reader: {tool: claude}}
exchange: {type: independent}
synthesizer: {tool: claude, inputs: [claims]}
outputs:
  memo: {type: summary, source: synthesizer, primary: true}
"""
    answer = {"memo": "one open issue"}
    if grouped:
        spec += "  views: {type: findings, source: participants, grouping: synthesizer}\n"
        answer["views"] = [{"members": ["F1"], "severity": "blocker"}]
    child = prepare(project, spec, goal=None, source=source.id)
    script = Responses(json.dumps(answer))
    assert runner.execute(child, ask=script)["status"] == "done"
    assert '"status": "open"' in script.prompts[0]
    assert '"status": "dismissed", "first_run"' not in script.prompts[0]
    assert '"status": "resolved", "first_run"' not in script.prompts[0]
    assert "intentional" not in script.prompts[0].split('"history"')[0]
    if grouped:
        assert fd.load(child).get("F1").status == "open"


def test_reopen_from_the_terminal_and_the_page(project):
    _, run = original(project)
    fd.dismiss(run, "F1", "by mistake")
    refused = web.Service(project.root, can_approve=False)
    with pytest.raises(web.ApiError, match="read-only"):
        refused.reopen(str(run.id), "F1")
    page = web.Service(project.root, can_approve=True)
    assert "reopen" in page.run(str(run.id))["actions"]
    assert page.reopen(str(run.id), "F1")["finding"]["status"] == "open"
    assert json.loads(run.report_json.read_text())["outputs"]["views"]["value"][0]["status"] == (
        "open"
    )
    with pytest.raises(web.ApiError, match="only a closed or dismissed"):
        page.reopen(str(run.id), "F1")
    fd.close(run, "F1")
    result = CliRunner().invoke(commands.app, ["reopen", "F1", "--run", str(run.id)])
    assert result.exit_code == 0 and "F1 is open again" in result.output
    assert CliRunner().invoke(commands.app, ["reopen", "F1", "--run", str(run.id)]).exit_code


@pytest.mark.parametrize(
    "key,words",
    [
        ("response-analyst", "answer from analyst"),
        ("reply-0-on-call", "answer from on-call to question 1"),
        ("lead-2", "turn 3 of the lead"),
        ("closing-lead", "conclusion of the lead"),
        ("round-2-left (3 rounds)", "round 2 turn from left (3 rounds)"),
        ("critique-0-peer", "critique 1 from peer"),
        ("v1", "revision 1"),
        ("claims-reader", "findings from reader"),
        ("judge-reader", "recheck by reader"),
        ("synthesis", "sections from the synthesizer"),
        ("output record", "result record"),
        ("private turn", "private turn"),
    ],
)
def test_calls_have_readable_names(key, words):
    assert runner.describe_call(key) == words


def test_a_description_never_reaches_the_plan(project):
    from conftest import fake_preflight

    from comitia import contract, service

    plain = contract.parse(REVIEW)
    described = contract.parse("description: Use it before a release.\n" + REVIEW)
    assert contract.render(described).startswith("description: Use it before a release.")
    plans = [
        service.check(
            project.root, "x", spec, [project.root / "PRD.md"], preflight=fake_preflight
        )[0]
        for spec in (plain, described)
    ]
    assert plans[0].plan_id == plans[1].plan_id
    assert "description" not in json.dumps(plans[1].dump()["spec"])
    assert all(contract.parse(text).description for text in recipe.builtins().values())
    page = web.Service(project.root, can_approve=False)
    rows = [row for row in page.recipes()["recipes"] if row["source"] == "builtin"]
    assert rows and all(row["description"] for row in rows)


def test_compare_shows_what_each_run_concluded(project):
    first = prepare(project)
    runner.execute(first, ask=Responses("Start with quotas."))
    second = prepare(project)
    runner.execute(second, ask=Responses("Start with sign-in."))
    page = web.Service(project.root, can_approve=False)
    sides = page.compare(str(first.id), str(second.id))["runs"]
    assert [s["result"]["output"]["value"][0]["value"] for s in sides] == [
        "Start with quotas.",
        "Start with sign-in.",
    ]
    _, review = original(project)
    assert page.compare(str(first.id), str(review.id))["runs"][1]["result"] is None
