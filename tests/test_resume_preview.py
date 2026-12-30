import json

from test_delphi import DELPHI, build, enforced
from test_routing import PANEL
from test_runner import DIRECT, prepare
from typer.testing import CliRunner

from comitia import commands, records, runner, service


def test_check_keeps_turns_and_counts_attempts_without_mutating(project):
    run = prepare(project, DIRECT.replace("exchange:", "  peer: {tool: claude}\nexchange:"))
    ledger = records.Ledger(run)
    ledger.begin("response-reader", "reader", "response", 2)
    ledger.finish("response-reader", value="PRIVATE")
    ledger.begin("response-peer", "peer", "response", 2)
    run.update_state(status="stopped")

    def snapshot():
        return {p: p.read_bytes() for p in run.path.rglob("*") if p.is_file()}

    before = snapshot()
    skipped = CliRunner().invoke(
        commands.app, ["resume", str(run.id), "--check", "--uncertain", "skip", "--json"]
    )
    assert skipped.exit_code == 0 and json.loads(skipped.output)["max_sessions"] == 0
    assert before == snapshot()
    result = CliRunner().invoke(commands.app, ["resume", str(run.id), "--check", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["kept"] == ["response-reader"] and data["todo"] == ["response-peer"]
    assert data["max_sessions"] == 1 and data["uncertain"] == ["retry", "skip"]
    assert "PRIVATE" not in result.output and snapshot() == before


def test_early_close_and_changed_input(project):
    path = project.root / "PRD.md"
    run = prepare(project, PANEL, material=[path])
    ledger = records.Ledger(run)
    ledger.begin("lead-0", "lead", "dispatch", 2)
    ledger.finish("lead-0", value={"final": "PRIVATE"})
    run.update_state(status="stopped")
    out = service.preview_resume(run)
    assert out["max_sessions"] == 0 and out["todo"] == []
    path.write_text("changed")
    checked = CliRunner().invoke(commands.app, ["resume", str(run.id), "--check", "--json"])
    assert checked.exit_code == 2 and json.loads(checked.output)["refusals"]
    for options in ([], ["--json"]):
        actual = CliRunner().invoke(commands.app, ["resume", str(run.id), *options])
        assert actual.exit_code == 2
        message = json.loads(actual.stdout)["error"] if options else actual.stderr.strip()
        assert message == " ".join(json.loads(checked.output)["refusals"])
    assert run.read_state()["status"] == "stopped"


def test_no_member_calls_after_immediate_human_close(project):
    spec = PANEL.replace("lead: {tool: claude", "lead: {human: true").replace(
        "type: transcript, source: exchange", "type: findings, source: participants"
    )
    run = prepare(project, spec)
    assert runner.execute(run)["status"] == "waiting"
    req = runner.report(run)["pending"]
    service.resume(
        run, lambda _: "terminal", role="lead", request_id=req["id"], reply='{"final":"Done"}'
    )
    assert runner.execute(run)["status"] == "waiting"
    assert runner.report(run)["pending"]["phase"] == "claims"
    data = service.preview_resume(run)
    assert data["max_sessions"] == 0 and len(data["todo"]) == 1
    assert "lead" not in json.dumps(data)
    assert data["awaiting_reply"] and data["resume_command"] is None


def test_anonymous_preview(project):
    run = build(project, DELPHI)
    run.update_state(status="stopped")
    out = service.preview_resume(run, preflight=enforced)
    assert out["max_sessions"] == 6 and "secret" not in json.dumps(out)
    from comitia import web

    page = web.Service(project.root, can_approve=True, preflight=enforced)
    work = page.resumption(str(run.id))["resume_work"]
    assert work["anonymous"] and work["max_sessions"] == 6
    assert not (work["kept"] or work["todo"] or work["missing"])


def test_anonymous_preview_redacts_preflight_refusal(project, monkeypatch):
    from comitia import plan

    run = build(project, DELPHI)
    run.update_state(status="stopped")

    def refuse(*args):
        raise plan.PlanError("secret has a changed provider route")

    monkeypatch.setattr(service, "resume_versions", refuse)
    result = CliRunner().invoke(commands.app, ["resume", str(run.id), "--check", "--json"])
    assert result.exit_code == 2 and "secret" not in result.output
    data = json.loads(result.output)
    assert data["refusals"] and data["resume_command"] is None


def test_preview_rejects_actions_and_displays_remaining_work(project):
    run = prepare(project)
    run.update_state(status="stopped")
    cli = CliRunner()
    args = ["resume", str(run.id), "--check"]
    for action in [["--uncertain", "retry"], ["--background"], ["--reply", "no"]]:
        result = cli.invoke(commands.app, [*args, *action])
        assert result.exit_code != 0 and "Use --check alone" in result.output
    shown = cli.invoke(commands.app, args)
    assert shown.exit_code == 0 and "response-reader" in shown.output
    assert "Sessions: at most 2 more" in shown.output
    assert run.read_state()["status"] == "stopped"


def test_exhausted_uncertain_turn_is_missing(project):
    run = prepare(project, DIRECT + "attempts: 1\n")
    ledger = records.Ledger(run)
    ledger.begin("response-reader", "reader", "response", 1)
    run.update_state(status="stopped")
    preview = service.preview_resume(run)
    assert preview["missing"] == ["response-reader"]
    assert preview["uncertain"] == ["skip"] and preview["max_sessions"] == 0


def test_committed_targets_and_revision_stop_narrow_the_preview(project):
    from test_drafts import CHANGE, DRAFT

    panel = prepare(project, PANEL)
    ledger = records.Ledger(panel)
    ledger.begin("lead-0", "lead", "dispatch", 2)
    ledger.finish("lead-0", value={"to": ["a"], "question": "read?"})
    panel.update_state(status="stopped")
    preview = service.preview_resume(panel)
    assert "reply-0-a" in preview["todo"] and "reply-0-b" not in preview["todo"]
    assert preview["max_sessions"] == 10

    draft = prepare(project, DRAFT, material=[project.root / "PRD.md"])
    ledger = records.Ledger(draft)
    ledger.begin("critique-0-reader", "reader", "critique", 2)
    ledger.finish("critique-0-reader", value="clarify")
    ledger.begin("v1", "editor", "revise", 2)
    ledger.finish("v1", value=CHANGE)
    draft.update_state(status="stopped")
    preview = service.preview_resume(draft)
    assert not preview["todo"] and preview["max_sessions"] == 0


def test_exhausted_lead_can_dispatch_on_explicit_retry(project):
    panel = prepare(project, PANEL + "attempts: 1\n")
    ledger = records.Ledger(panel)
    ledger.begin("lead-0", "lead", "dispatch", 1)
    ledger.finish("lead-0", error="invalid")
    panel.update_state(status="stopped")
    preview = service.preview_resume(panel)
    assert not preview["missing"]
    assert "lead-0" in preview["todo"] and preview["max_sessions"] > 0


def test_retried_closing_turn_enables_claims_without_repeating_the_opening(project):
    from test_claims import REVIEW
    from test_runner import Responses

    spec = REVIEW.replace("type: independent", "type: discussion, max_rounds: 2")
    run = prepare(project, spec + "attempts: 1\n")
    ledger = records.Ledger(run)
    ledger.begin("round-1-reader", "reader", "round", 1)
    ledger.finish("round-1-reader", value="opening")
    ledger.begin("round-2-reader", "reader", "round", 1)
    ledger.finish("round-2-reader", error="invalid")
    run.update_state(status="stopped")
    preview = service.preview_resume(run)
    assert preview["todo"] == ["round-2-reader", "claims-reader"]
    assert preview["max_sessions"] == 2
    assert preview["kept"] == ["round-1-reader"] and not preview["missing"]
    service.resume(run, lambda _: "terminal")
    script = Responses("closing", "[]")
    assert runner.execute(run, ask=script)["status"] == "done"
    assert len(script.prompts) == 2


def test_extraction_preview_uses_sealed_closing_turns(project):
    from test_runner import Responses

    spec = (
        DIRECT.replace("exchange:", "  peer: {tool: claude}\nexchange:")
        .replace("type: independent", "type: discussion, max_rounds: 2, visibility: shared")
        .replace("responses, source: participants", "transcript, source: exchange")
    )
    parent = prepare(project, spec)
    ledger = records.Ledger(parent)
    p, _ = records.verify(parent)
    rows = []
    for n, who in [(1, "reader"), (1, "peer"), (2, "peer")]:
        key = f"round-{n}-{who}"
        rows.append(dict(id=key, role=who, kind="shared_turns", value="text", audience=None))
    ledger.begin("round-2-reader", "reader", "round", 1)
    ledger.finish("round-2-reader", error="invalid")
    ledger.seal(p, rows)
    parent.update_state(status="partial")
    child = prepare(
        project,
        spec.replace("transcript, source: exchange", "findings, source: participants"),
        goal=None,
        source=parent.id,
    )
    child.update_state(status="stopped")
    preview = service.preview_resume(child)
    assert preview["todo"] == ["claims-peer"]
    assert preview["max_sessions"] == records.verify(child)[0].max_sessions == 2
    service.resume(child, lambda _: "terminal")
    script = Responses("[]")
    assert runner.execute(child, ask=script)["status"] == "partial"
    assert len(script.prompts) == 1


def test_terminal_displays_locked_work_before_approval(project, monkeypatch):
    from comitia import cli

    run = prepare(project, DIRECT.replace("exchange:", "  peer: {tool: claude}\nexchange:"))
    ledger = records.Ledger(run)
    ledger.begin("response-reader", "reader", "response", 2)
    ledger.finish("response-reader", value="PRIVATE")
    ledger.begin("response-peer", "peer", "response", 2)
    run.update_state(status="stopped")
    project.write(".comitia.yml", "approval: strict")
    monkeypatch.setattr(cli, "_interactive", lambda: True)

    def decline(question):
        print(question)
        return False

    monkeypatch.setattr(cli, "_confirm", decline)
    monkeypatch.setattr(cli, "_prompt_stderr", lambda: False)
    for choice, remaining in [("retry", 1), ("skip", 0)]:
        result = CliRunner().invoke(commands.app, ["resume", str(run.id), "--uncertain", choice])
        assert result.exit_code == cli.EXIT_NOT_APPROVED
        assert "Approve resume?" in result.output
        shown = result.stdout.split("Approve resume?")[0]
        assert "Keeps     response-reader" in shown
        assert f"at most {remaining} more" in shown and "PRIVATE" not in shown
        if choice == "skip":
            assert "Missing   response-peer" in shown
        else:
            assert "May run   response-peer" in shown and "duplicate work" in shown
        assert run.read_state()["status"] == "stopped"


def test_interactive_resume_does_not_reveal_private_schedule(project, monkeypatch):
    from test_runner import Responses
    from test_synthesis import BUNDLE

    from comitia import cli

    run = prepare(project, BUNDLE)
    assert runner.execute(run, ask=Responses("PRIVATE"))["status"] == "waiting"
    project.write(".comitia.yml", "approval: strict")
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    monkeypatch.setattr(cli, "_prompt_stderr", lambda: True)
    monkeypatch.setattr(cli, "_confirm", lambda question: False)
    result = CliRunner().invoke(commands.app, ["resume", str(run.id), "--json"])
    assert result.exit_code == cli.EXIT_NOT_APPROVED
    assert "private turn" in result.stderr
    assert "analyst" not in result.output and "PRIVATE" not in result.output
    assert json.loads(result.stdout)["error"]


def test_terminal_skip_prunes_unreachable_chair_dispatches(project, monkeypatch):
    from comitia import cli

    run = prepare(project, PANEL)
    ledger = records.Ledger(run)
    ledger.begin("lead-0", "lead", "dispatch", 2)
    run.update_state(status="stopped")
    project.write(".comitia.yml", "approval: strict")
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    monkeypatch.setattr(cli, "_confirm", lambda _: False)
    result = CliRunner().invoke(commands.app, ["resume", str(run.id), "--uncertain", "skip"])
    assert result.exit_code == cli.EXIT_NOT_APPROVED
    assert "Missing   lead-0" in result.output
    assert "May run   nothing" in result.output and "at most 0 more" in result.output
    assert "reply-0" not in result.output


def test_human_only_recovery_reads_verified_copies(project):
    import pytest

    from comitia import plan

    spec = DIRECT.replace(
        "  reader: {tool: claude}",
        "  reader: {human: true}\n  peer: {human: true, instructions: private.md}",
    )
    instructions = project.write("private.md", "Check the approved copy")
    path = project.root / "PRD.md"
    run = prepare(project, spec, material=[path])
    assert runner.execute(run)["status"] == "waiting"

    def reply():
        req = runner.report(run)["pending"]
        service.resume(
            run, lambda _: "terminal", role=req["role"], request_id=req["id"], reply="fixture"
        )

    reply()
    assert runner.execute(run)["status"] == "waiting"
    path.unlink()
    instructions.unlink()
    assert not service.preview_resume(run)["refusals"]
    reply()
    service.revalidate(run)
    assert runner.execute(run)["status"] == "done"
    item = records.verify_plan(run).material[0]
    (run.material / item.copy_name).write_text("changed copy")
    with pytest.raises(plan.PlanError, match="Captured material changed"):
        records.verify(run)


def test_browser_recovers_queued_wait_without_private_schedule(project):
    from conftest import fake_preflight

    from comitia import web

    run = prepare(project, DIRECT.replace("tool: claude", "human: true"))
    assert runner.execute(run)["status"] == "waiting"
    ledger = records.Ledger(run)
    ledger.data["pending"]["reply"] = "accepted"
    ledger.save()
    page = web.Service(
        project.root, can_approve=True, preflight=fake_preflight, spawn=runner.execute
    )
    for status in ("failed", "waiting"):
        run.update_state(status=status)
        preview = page.resumption(str(run.id))
        assert preview["turn_state"] == "queued" and "resume_work" not in preview
    page.resume(str(run.id), {})
    assert run.read_state()["status"] == "done"


def test_anonymous_approval_expires_when_another_estimate_is_interrupted(project):
    import pytest

    from comitia import web

    run = build(project, DELPHI)
    run.update_state(status="stopped")
    ledger = records.Ledger(run)
    ledger.begin("estimate-1-secret", "secret", "estimate", 1)
    page = web.Service(project.root, can_approve=True, preflight=enforced, spawn=lambda _: None)
    ref = str(run.id)
    before = page.resumption(ref, "skip")["resume_work"]
    ledger.finish("estimate-1-secret", error="interrupted", skip=True)
    ledger.begin("estimate-1-second", "second", "estimate", 1)
    after = page.resumption(ref, "skip")["resume_work"]
    assert before != after and dict(before, revision=after["revision"]) == after
    with pytest.raises(web.ApiError, match="Remaining work changed"):
        page.resume(ref, {"resume_work": before, "uncertain": "skip"})
    assert records.Ledger(run).data["calls"]["estimate-1-second"]["state"] == "started"
    page.resume(ref, {"resume_work": after, "uncertain": "skip"})
    assert records.Ledger(run).data["calls"]["estimate-1-second"]["skip"]


def test_unreadable_material_refuses_resume_without_exposing_os_error(project, monkeypatch):
    from pathlib import Path

    path = project.root / "PRD.md"
    run = prepare(project, material=[path])
    run.update_state(status="stopped")
    original = Path.read_bytes

    def read(target):
        if target == path:
            raise PermissionError("PRIVATE location")
        return original(target)

    monkeypatch.setattr(Path, "read_bytes", read)
    for options in (["--check"], []):
        result = CliRunner().invoke(commands.app, ["resume", str(run.id), "--json", *options])
        assert result.exit_code == 2
        assert "file access" in result.stdout and "PRIVATE" not in result.stdout
        assert run.read_state()["status"] == "stopped"


def test_resume_rechecks_material_after_prompt(project, monkeypatch):
    path = project.root / "PRD.md"
    run = prepare(project, material=[path])
    run.update_state(status="stopped")

    def approve(*args, **kwargs):
        path.write_text("changed while approving")
        return "terminal"

    monkeypatch.setattr(commands.cli, "_approve", approve)
    result = CliRunner().invoke(commands.app, ["resume", str(run.id), "--json"])
    assert result.exit_code == 2 and "changed" in json.loads(result.stdout)["error"]
    assert not records.Ledger(run).data["calls"]


def test_cli_rechecks_resume_audience_after_preflight(project, monkeypatch):
    from comitia import control

    run = prepare(project)
    run.update_state(status="stopped")
    preview = service.preview_resume

    def handoff(*args, **kwargs):
        data = preview(*args, **kwargs)
        assert "response-reader" in data["todo"]
        monkeypatch.setattr(control, "turn_state", lambda _: ("actionable", "next"))
        return data

    monkeypatch.setattr(service, "preview_resume", handoff)
    result = CliRunner().invoke(commands.app, ["resume", str(run.id), "--check", "--json"])
    assert result.exit_code != 0
    assert "active request changed" in result.output and "reader" not in result.output
