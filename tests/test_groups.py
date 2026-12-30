import pytest
from test_claims import CLAIM, REVIEW
from test_runner import ByRole, Responses, prepare
from test_synthesis import reply

from comitia import findings as fd
from comitia import plan, runner

GROUP = REVIEW.replace(
    "outputs:",
    """attempts: 1
synthesizer: {human: true, inputs: [claims]}
outputs:
  view: {type: summary, source: synthesizer, primary: true}""",
).replace("type: findings", "grouping: synthesizer, type: findings")


@pytest.mark.parametrize(
    "members,severity",
    [
        (["F1"], "advice"),
        (["F9"], "blocker"),
        (["F1", "F1"], "blocker"),
        ([], "blocker"),
        (["F1"], "blocker"),
    ],
)
def test_grouping(project, members, severity):
    run = prepare(project, GROUP)
    ask = Responses(CLAIM)
    assert runner.execute(run, ask=ask)["status"] == "waiting"
    reply(run, {"views": [{"members": members, "severity": severity}], "view": "prose"})
    valid = members == ["F1"] and severity == "blocker"
    assert runner.execute(run, ask=ask)["status"] == ("done" if valid else "partial")
    out = runner.report(run)["outputs"]
    assert out["views"]["value"][0]["severity"] == "blocker"
    assert bool(out["views"]["groups"]) == valid
    assert ("G1 · blocker · F1" if valid else "Grouping failed") in run.report_md.read_text()
    assert out["view"]["value"] == "prose"
    assert out["view"]["status"] == ("available" if valid else "provisional")


def test_omitted_claim_keeps_originals_and_provisional_summary(project):
    run = prepare(project, GROUP)
    claims = '[{"title":"risk","severity":"blocker"},{"title":"cost","severity":"advice"}]'
    ask = Responses(claims)
    assert runner.execute(run, ask=ask)["status"] == "waiting"
    reply(run, {"views": [{"members": ["F1"], "severity": "blocker"}], "view": "incomplete"})
    assert runner.execute(run, ask=ask)["status"] == "partial"
    outputs = runner.report(run)["outputs"]
    assert outputs["views"]["status"] == "partial"
    assert outputs["views"]["groups"] == []
    assert [item["id"] for item in outputs["views"]["value"]] == ["F1", "F2"]
    assert outputs["view"]["status"] == "provisional"


def test_regroup(project):
    first = prepare(project, REVIEW + "reuse_inputs: [claims]\n")
    runner.execute(first, ask=Responses(CLAIM))
    fd.dismiss(first, "F1", "accepted")
    run = prepare(project, GROUP, goal=None, source=first.id)
    assert runner.execute(run, ask=Responses())["status"] == "waiting"
    assert "accepted" in runner.report(run)["pending"]["prompt"]
    reply(run, {"views": [{"members": ["F1"], "severity": "blocker"}], "view": "ok"})
    assert runner.execute(run, ask=Responses())["status"] == "done"
    assert fd.load(run).get("F1").dismissal.note == "accepted"
    from comitia import posting

    assert "risk" in posting.markdown(posting.compose(project.root, run, ["F1"], local=True))


def test_partial_source(project):
    two = REVIEW.replace("exchange:", "  peer: {tool: claude}\nexchange:")
    first = prepare(project, two + "reuse_inputs: [claims]")
    assert (
        runner.execute(first, ask=ByRole(reader=Responses("bad", "bad"), peer=Responses("[]")))[
            "status"
        ]
        == "partial"
    )
    run = prepare(project, GROUP, goal=None, source=first.id)
    runner.execute(run, ask=Responses())
    reply(run, {"views": [], "view": "summary"})
    assert runner.execute(run, ask=Responses())["status"] == "partial"
    assert runner.report(run)["outputs"]["views"]["status"] == "partial"


def test_failed_review_is_not_a_clean_review(project):
    first = prepare(project, REVIEW + "reuse_inputs: [claims]")
    assert runner.execute(first, ask=Responses("bad", "bad"))["status"] == "partial"
    with pytest.raises(plan.PlanError, match="no completed contributions"):
        prepare(project, GROUP, goal=None, source=first.id)
    clean = prepare(project, REVIEW + "reuse_inputs: [claims]")
    runner.execute(clean, ask=Responses("[]"))
    child = prepare(project, GROUP, goal=None, source=clean.id)
    runner.execute(child, ask=Responses())
    reply(child, {"views": [], "view": "No findings"})
    assert runner.execute(child, ask=Responses())["status"] == "done"


def test_resume_claim_saved_without_optional_link(project):
    from comitia import records

    run = prepare(project, GROUP)
    assert runner.execute(run, ask=Responses(CLAIM))["status"] == "waiting"
    ledger = records.Ledger(run)
    ledger.data["calls"]["claims-reader"]["value"][0].pop("same_as")
    ledger.save()
    reply(run, {"views": [{"members": ["F1"], "severity": "blocker"}], "view": "ok"})
    assert runner.execute(run, ask=Responses())["status"] == "done"
    assert fd.load(run).get("F1").title == "risk"


@pytest.mark.parametrize(
    "answers,expected_status,exit_code",
    [
        ({"reader": "bad"}, "partial", 1),
        ({"reader": "[]"}, "done", 0),
        ({"reader": "bad", "peer": "[]"}, "partial", 0),
    ],
)
def test_foreground_exit_requires_a_committed_answer(
    project, monkeypatch, answers, expected_status, exit_code
):
    import json
    import shlex
    from functools import partial

    from conftest import fake_preflight
    from typer.testing import CliRunner

    from comitia import cli, commands, service

    spec = REVIEW
    if "peer" in answers:
        spec = spec.replace("exchange:", "  peer: {tool: claude}\nexchange:")
    project.write("recipes/test.yml", spec)
    monkeypatch.setattr(service, "check", partial(service.check, preflight=fake_preflight))
    ask = ByRole(**{role: Responses(answer, answer) for role, answer in answers.items()})
    monkeypatch.setattr(
        service, "execute", lambda folder, cancel: runner.execute(folder, cancel=cancel, ask=ask)
    )
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    monkeypatch.setattr(cli, "_prompt_stderr", lambda: True)
    monkeypatch.setattr(cli, "_confirm", lambda _: True)
    terminal = CliRunner()
    checked = terminal.invoke(commands.app, ["check", "test", "--material", "PRD.md", "--json"])
    assert checked.exit_code == 0, checked.output
    args = shlex.split(json.loads(checked.output)["run_command"])[1:]
    result = terminal.invoke(commands.app, [*args, "--json"])
    assert result.exit_code == exit_code, result.output
    data = json.loads(result.stdout)
    assert data["status"] == expected_status
    assert bool(data["failures"]) == (expected_status == "partial")


def test_regroup_keeps_approved_findings_when_parent_is_annotated(project):
    from comitia import service

    first = prepare(project, REVIEW + "reuse_inputs: [claims]\n")
    runner.execute(first, ask=Responses(CLAIM))
    run = prepare(project, GROUP, goal=None, source=first.id)
    assert runner.execute(run, ask=Responses())["status"] == "waiting"
    # Older clients permitted annotations while a human turn was pending.
    fd.note(run, "F1", "existing note")
    fd.dismiss(first, "F1", "later change")
    assert not service.preview_resume(run)["refusals"]
    reply(run, {"views": [{"members": ["F1"], "severity": "blocker"}], "view": "ok"})
    assert runner.execute(run, ask=Responses())["status"] == "done"
    from comitia import posting

    assert fd.load(run).get("F1").status == "dismissed"
    assert fd.load(first).get("F1").status == "dismissed"
    assert "later change" not in run.report_md.read_text()
    assert [n.text for n in fd.load(run).get("F1").notes] == ["existing note"]
    with pytest.raises(posting.PostError, match="no open finding"):
        posting.compose(project.root, run, local=True)


def test_reused_claims_capture_dismissal_without_forwarding_new_author_text(project):
    from test_reuse import MINUTES

    from comitia import records

    first = prepare(project, REVIEW + "reuse_inputs: [claims]\n")
    runner.execute(first, ask=Responses(CLAIM))
    original = records.Ledger(first).snapshot()
    summary = MINUTES.replace("[responses]", "[claims]")
    before = prepare(project, summary, goal=None, source=first.id)
    fd.dismiss(first, "F1", "private late dismissal")
    after = prepare(project, summary, goal=None, source=first.id)
    for run, expected in [(before, "open"), (after, "dismissed")]:
        assert runner.execute(run, ask=Responses())["status"] == "waiting"
        prompt = runner.report(run)["pending"]["prompt"]
        assert expected in prompt and "private late dismissal" not in prompt
        reply(run, {"minutes": "Reviewed"})
        assert runner.execute(run, ask=Responses())["status"] == "done"
    assert records.Ledger(first).snapshot() == original


def test_paused_synthesis_honors_previously_sealed_attribution(project):
    from comitia import records

    run = prepare(project, GROUP)
    assert runner.execute(run, ask=Responses(CLAIM))["status"] == "waiting"
    ledger = records.Ledger(run)
    sealed = ledger.data["sealed"]
    [claim] = [r for r in sealed["body"]["records"] if r["kind"] == "claims"]
    claim["value"]["families"] = []
    claim["value"]["history"][0]["note"] = "original history"
    sealed["digest"] = records.digest(sealed["body"])
    req = ledger.data["pending"]
    req["prompt"] = req["prompt"].replace('"families": ["anthropic"]', '"families": []')
    req["prompt"] = req["prompt"].replace('"note": "raised"', '"note": "original history"')
    assert "original history" in req["prompt"]
    ledger.save()
    reply(run, {"views": [{"members": ["F1"], "severity": "blocker"}], "view": "ok"})
    assert runner.execute(run, ask=Responses())["status"] == "done"
    assert records.Ledger(run).snapshot(sealed["digest"]) == sealed["body"]
    assert fd.load(run).get("F1").families == ["anthropic"]


def test_no_synthesis_or_successful_exit_when_every_review_failed(project, monkeypatch):
    import json

    import typer
    from test_delphi import build

    from comitia import commands, records, service

    run = build(project, GROUP.replace("human: true", "tool: claude"))
    answers = Responses("invalid", '{"views": [], "view": "No problems"}')
    monkeypatch.setattr(
        service,
        "execute",
        lambda folder, cancel: runner.execute(folder, ask=answers, cancel=cancel),
    )
    with pytest.raises(typer.Exit) as exc:
        commands.launch(run, False, True)
    assert exc.value.exit_code == 1
    assert len(answers.prompts) == 1
    assert "synthesis" not in records.Ledger(run).data["calls"]
    data = runner.report(run)
    assert data["status"] == "partial"
    assert data["outputs"]["view"]["status"] == "missing"
    assert data["outputs"]["views"]["groups"] == []
    assert "No problems" not in json.dumps(data)


def test_valid_empty_claims_still_prompt_the_writer(project):
    run = prepare(project, GROUP)
    assert runner.execute(run, ask=Responses("[]"))["status"] == "waiting"
    reply(run, {"views": [], "view": "No issues found."})
    assert runner.execute(run, ask=Responses())["status"] == "done"
    assert runner.report(run)["outputs"]["view"]["status"] == "available"


@pytest.mark.parametrize("queued", [False, True])
def test_old_writer_request_cleared_if_all_participant_attempts_failed(project, queued):
    import time

    from comitia import records, service

    run = prepare(project, GROUP)
    ledger = records.Ledger(run)
    ledger.begin("claims-reader", "reader", "claims", 1)
    ledger.finish("claims-reader", error="failed")
    run.update_state(status="stopped")
    assert service.preview_resume(run)["todo"] == ["claims-reader", "synthesis"]
    ledger.data["pending"] = dict(
        id="old",
        key="synthesis",
        role="synthesizer",
        phase="synthesis",
        expires=time.time() + 1800,
        prompt="obsolete request",
    )
    if queued:
        ledger.data["pending"]["reply"] = "already queued"
    ledger.save()
    run.update_state(status="waiting")
    preview = service.preview_resume(run)
    assert not preview["awaiting_reply"] and preview["resume_command"]
    if not queued:
        with pytest.raises(plan.PlanError, match="without a reply"):
            reply(run, {"views": [], "view": "unsupported"})
    service.resume(run, lambda _: "terminal")
    assert runner.execute(run, ask=Responses())["status"] == "partial"
    assert records.Ledger(run).data["pending"] is None
    assert runner.report(run)["outputs"]["view"]["status"] == "missing"


def test_old_committed_writer_reply_preserved_but_not_published_without_evidence(project):
    from comitia import records, service

    run = prepare(project, GROUP)
    ledger = records.Ledger(run)
    ledger.begin("claims-reader", "reader", "claims", 1)
    ledger.finish("claims-reader", error="failed")
    ledger.begin("synthesis", "synthesizer", "synthesis", 1)
    value = {"views": [], "view": "Unsupported conclusion"}
    ledger.finish("synthesis", value=value)
    run.update_state(status="stopped")
    service.resume(run, lambda _: "terminal")
    assert runner.execute(run, ask=Responses("invalid"))["status"] == "partial"
    assert records.Ledger(run).data["calls"]["synthesis"]["value"] == value
    output = runner.report(run)["outputs"]["view"]
    assert output["status"] == "missing" and output["value"] is None
    assert "retained in the ledger" in output["diagnostic"]


@pytest.mark.parametrize("damage", ["replace", "duplicate"])
def test_regroup_rejects_replaced_participant_claim(project, damage):
    import json

    first = prepare(project, REVIEW + "reuse_inputs: [claims]\n")
    assert runner.execute(first, ask=Responses(CLAIM))["status"] == "done"
    data = json.loads(first.findings.read_text())
    if damage == "duplicate":
        data["findings"].append(data["findings"][0])
    else:
        data["findings"][0]["title"] = "replacement"
    first.findings.write_text(json.dumps(data))
    with pytest.raises(plan.PlanError, match="sealed participant claims"):
        prepare(project, GROUP, goal=None, source=first.id)


def test_regroup_preserves_sealed_attribution_and_author_notes(project):
    import json

    first = prepare(project, REVIEW + "reuse_inputs: [claims]\n")
    assert runner.execute(first, ask=Responses(CLAIM))["status"] == "done"
    data = json.loads(first.findings.read_text())
    data["findings"][0]["families"] = ["replacement"]
    first.findings.write_text(json.dumps(data))
    fd.note(first, "F1", "triage complete")
    child = prepare(project, GROUP, goal=None, source=first.id)
    assert runner.execute(child, ask=Responses())["status"] == "waiting"
    prompt = runner.report(child)["pending"]["prompt"]
    assert "replacement" not in prompt and "triage complete" in prompt
    assert fd.load(child).get("F1").families == ["anthropic"]


def test_resume_uses_regrouping_projection_approved_before_upgrade(project, monkeypatch):
    import json

    first = prepare(project, REVIEW + "reuse_inputs: [claims]\n")
    assert runner.execute(first, ask=Responses(CLAIM))["status"] == "done"
    data = json.loads(first.findings.read_text())
    data["findings"][0]["families"] = ["previously approved"]
    first.findings.write_text(json.dumps(data))
    with monkeypatch.context() as patch:
        patch.setattr(fd.Outcome, "bind_annotations", lambda self, rows: None)
        child = prepare(project, GROUP, goal=None, source=first.id)
        assert runner.execute(child, ask=Responses())["status"] == "waiting"
        assert "previously approved" in runner.report(child)["pending"]["prompt"]
        reply(child, {"views": [{"members": ["F1"], "severity": "blocker"}], "view": "accepted"})
    assert runner.execute(child, ask=Responses())["status"] == "done"
