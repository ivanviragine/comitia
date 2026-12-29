import json
import subprocess

import pytest
from conftest import fake_preflight
from test_binding import DIRECT
from test_routing import PANEL
from test_runner import Responses, prepare

from comitia import runner, service, web
from comitia.web.service import ApiError


def test_pending_human_does_not_see_independent_answer(project):
    run = prepare(project, DIRECT.replace("exchange:", "  other: {human: true}\nexchange:"))
    ask = Responses("PEER_SECRET")
    assert runner.execute(run, ask=ask)["status"] == "waiting"
    page = web.Service(project.root, can_approve=False)
    for output in (
        json.dumps(page.run(str(run.id))),
        runner.render(runner.report(run)),
        run.report_json.read_text(),
        run.report_md.read_text(),
        run.report_html.read_text(),
    ):
        assert "PEER_SECRET" not in output
    with pytest.raises(ApiError):
        page.turn(str(run.id), "response-reader")
    pending = runner.report(run)["pending"]
    service.resume(run, lambda _: "user", role="other", request_id=pending["id"], reply="mine")
    assert runner.execute(run, ask=ask)["status"] == "done"
    assert "PEER_SECRET" in run.report_md.read_text()


def test_narrow_synthesizer_does_not_see_already_committed_transcript(project):
    spec = PANEL.replace(
        "outputs:",
        "synthesizer: {human: true, inputs: [verdict]}\noutputs:\n"
        "  notes: {source: synthesizer, type: summary, primary: true}",
    )
    run = prepare(project, spec, goal="SECRET_GOAL")
    ask = Responses('{"to":["a"],"question":"check"}', "PEER_SECRET", '{"final":"allowed"}')
    assert runner.execute(run, ask=ask)["status"] == "waiting"
    view = web.Service(project.root, can_approve=False).run(str(run.id))
    assert "allowed" in view["pending"]["prompt"]
    assert "SECRET" not in json.dumps(view)
    assert not view["outputs"]


def test_waiting_and_queued_across_browser_reads(project):
    spec = PANEL.replace(
        "outputs:",
        "synthesizer: {human: true, inputs: [verdict]}\noutputs:\n"
        "  notes: {source: synthesizer, type: summary, primary: true}",
    )
    run = prepare(
        project, spec, goal="HIDDEN_GOAL", material=[project.write("HIDDEN_PATH.md", "HIDDEN_BODY")]
    )
    ask = Responses('{"to":["a"],"question":"check"}', "HIDDEN_ANSWER", '{"final":"allowed"}')
    assert runner.execute(run, ask=ask)["status"] == "waiting"
    page = web.Service(project.root, can_approve=True, preflight=fake_preflight)
    ref = str(run.id)
    req = page.run(ref)["pending"]
    for phase in ("actionable", "queued"):
        reads = [page.runs(), page.run(ref), page.resumption(ref)]
        assert "HIDDEN_" not in json.dumps(reads)
        assert reads[1]["turn_state"] == phase
        assert "plan" not in reads[1] and "plan" not in reads[2]
        with pytest.raises(ApiError):
            page.material(ref)
        with pytest.raises(ApiError):
            page.turn(ref, "reply-0-a")
        if phase == "actionable":
            service.resume(
                run,
                lambda _: "test",
                role=req["role"],
                request_id=req["id"],
                reply='{"notes":"HIDDEN_SUBMISSION"}',
            )
    assert runner.execute(run, ask=ask)["status"] == "done"
    assert "HIDDEN_GOAL" in json.dumps(page.runs())


def test_chair_actions_and_corrections(project):
    recipe = PANEL.replace(
        "tool: claude, authority: moderate", "human: true, authority: moderate"
    ).replace("max_rounds: 2", "max_rounds: 1")
    run = prepare(project, recipe, goal="Question")
    ask = Responses("Answer")
    page = web.Service(project.root, can_approve=True, preflight=fake_preflight)

    def pending():
        assert runner.execute(run, ask=ask)["status"] == "waiting"
        return page.run(str(run.id))["pending"]

    def send(r, value):
        service.resume(run, lambda _: "test", role=r["role"], request_id=r["id"], reply=value)

    first = pending()
    assert first["turn_action"]["recipients"] == ["a", "b"]
    assert first["turn_action"]["authority"] == "moderate"
    send(first, "wrong")
    again = pending()
    assert again["id"] != first["id"]
    assert again["turn_action"] == {**first["turn_action"], "request_id": again["id"]}
    assert first["turn_action"]["actions"] == ["ask", "close"]
    send(again, '{"to":["b"],"question":"ready?"}')
    last = pending()
    action = last["turn_action"]
    assert action["remaining"] == 0 and action["recipients"] == []
    assert action["actions"] == ["close"]
    assert action["history"][-2]["to"] == ["b"]
    assert action["history"][-1]["value"] == "Answer"
    send(last, '{"final":"yes"}')
    assert runner.execute(run, ask=ask)["status"] == "done"


def test_existing_request_without_action_and_participant_chair(project):
    from comitia import records

    spec = PANEL.replace(
        "lead: {tool: claude, authority: moderate}",
        "  chair: {human: true}\nlead: {participant: chair, authority: decide}",
    )
    run = prepare(project, spec)
    assert runner.execute(run)["status"] == "waiting"
    ledger = records.Ledger(run)
    req = ledger.data["pending"]
    assert req["role"] == "chair"
    assert req.pop("turn_action")["recipients"] == ["a", "b"]
    ledger.save()
    service.resume(
        run, lambda _: "test", role="chair", request_id=req["id"], reply='{"final":"keep"}'
    )
    assert runner.execute(run)["status"] == "done"


def test_restricted_mutations_and_preview_refusal(project, monkeypatch):
    from comitia import plan

    run = prepare(project, DIRECT.replace("tool: claude", "human: true"))
    assert runner.execute(run)["status"] == "waiting"
    page = web.Service(project.root, can_approve=True, preflight=fake_preflight)
    ref = str(run.id)
    for attempt in (
        lambda: page.note(ref, "F1", {"text": "OK"}),
        lambda: page.dismiss(ref, "F1", {"note": "OK"}),
        lambda: page.post_preview(ref, {}),
        lambda: page.post(ref, {}),
        lambda: page.compare(ref, ref),
    ):
        with pytest.raises(ApiError, match="pending request"):
            attempt()

    def refuse(*args, **kwargs):
        raise plan.PlanError("HIDDEN_FILE from HIDDEN_ROLE")

    monkeypatch.setattr(service, "resume_versions", refuse)
    for action in (lambda: page.resumption(ref), lambda: page.resume(ref, {})):
        with pytest.raises(ApiError) as exc:
            action()
        assert "HIDDEN_" not in str(exc.value)


@pytest.mark.parametrize("bad", ["invalid", {}, {"id": ""}, {"id": "wrong", "prompt": "SECRET"}])
def test_malformed_request_is_not_an_owner_view(project, bad):
    from comitia import records

    run = prepare(project, goal="SECRET")
    ledger = records.Ledger(run)
    ledger.data["pending"] = bad
    ledger.save()
    page = web.Service(project.root, can_approve=True)
    assert "SECRET" not in json.dumps(page.runs())
    with pytest.raises(ApiError) as error:
        page.run(str(run.id))
    assert error.value.status == 409


def test_changed_audience_during_progress(project, monkeypatch):
    from comitia import control, records

    run = prepare(project, goal="SECRET")
    records.Ledger(run).save()
    run.update_state(status="stopped")

    def change(folder, *, verified):
        ledger = records.Ledger(folder)
        ledger.data["pending"] = dict(
            id="q", role="lead", prompt="hello", key="key", phase="reply", expires=1, reply="SECRET"
        )
        ledger.save()
        return []

    monkeypatch.setattr(control, "progress", change)
    with pytest.raises(ApiError, match="active request changed"):
        web.Service(project.root, can_approve=True).run(str(run.id))


def test_preflight_version_disclosure(project):
    spec = PANEL.replace(
        "tool: claude, authority: moderate", "human: true, authority: moderate"
    ).replace("  a:", "  hidden_role:")
    run = prepare(project, spec)
    assert runner.execute(run)["status"] == "waiting"

    def updated(req):
        report = fake_preflight(req)
        return report.model_copy(
            update={
                "provenance": report.provenance.model_copy(update={"installed_version": "1.0.2"})
            }
        )

    page = web.Service(project.root, can_approve=True, preflight=updated, spawn=lambda _: None)
    ref = str(run.id)
    changes = page.resumption(ref)["version_changes"]
    assert "1.0.2" in str(changes) and "hidden_role" not in str(changes)
    with pytest.raises(ApiError, match="versions changed"):
        page.resume(ref, {})
    page.resume(ref, {"version_changes": changes})


def test_waiting_without_request_has_no_preview(project):
    from comitia import records

    run = prepare(project)
    records.Ledger(run).save()
    run.update_state(status="waiting")
    page = web.Service(project.root, can_approve=True, preflight=lambda _: pytest.fail("preflight"))
    with pytest.raises(ApiError, match="verified request"):
        page.resumption(str(run.id))


def test_sealed_exchange_hidden_while_human_synthesizes(project):
    run = prepare(
        project,
        PANEL.replace(
            "outputs:",
            "synthesizer: {human: true, inputs: [verdict]}\noutputs:\n"
            "  notes: {source: synthesizer, type: summary, primary: true}",
        ),
    )
    assert runner.execute(run, ask=Responses('{"final":"allowed"}'))["status"] == "waiting"
    page = web.Service(project.root, can_approve=True, preflight=fake_preflight)
    for key in ("source", "prior"):
        with pytest.raises(ApiError, match="pending request"):
            page.check({"recipe": "brief", key: run.id})
    with pytest.raises(ApiError, match="pending request"):
        page.check({"recipe": "brief", "pr": 3, "pr_run": run.id})


def test_missing_or_malformed_ledger_stays_restricted(project):
    from comitia import records

    run = prepare(project, goal="HIDDEN")
    run.update_state(status="waiting")
    ledger = records.Ledger(run)
    ledger.path.unlink()
    assert runner.report(run)["roster"] == []
    page = web.Service(project.root, can_approve=False)
    assert page.runs()["runs"][0]["status"] == "unavailable"
    assert page.run(str(run.id))["turn_state"] == "restricted"
    assert "HIDDEN" not in json.dumps(page.runs())


def test_startup_failure_before_first_ledger(project):
    from comitia import records

    run = prepare(project, goal="Release check")
    records.Ledger(run).path.unlink()
    run.update_state(status="failed", reason="Stopped before startup")
    page = web.Service(project.root, can_approve=False)
    assert page.run(str(run.id))["goal"] == "Release check"
    assert page.runs()["runs"][0]["goal"] == "Release check"


def test_cli_history_and_annotations_respect_pending_and_queued_turns(project):
    from test_claims import CLAIM, REVIEW
    from typer.testing import CliRunner

    from comitia import commands

    spec = REVIEW.replace(
        "outputs:",
        "synthesizer: {human: true, inputs: [goal]}\noutputs:\n"
        "  summary: {source: synthesizer, type: summary, primary: true}",
    )
    subprocess.run(["git", "init", "-q", str(project.root)], check=True)
    run = prepare(project, spec, goal="PRIVATE GOAL")
    assert runner.execute(run, ask=Responses(CLAIM))["status"] == "waiting"
    request = runner.report(run)["pending"]
    terminal = CliRunner()
    for queued in (False, True):
        if queued:
            service.resume(
                run,
                lambda _: "user",
                role=request["role"],
                request_id=request["id"],
                reply='{"summary":"OK"}',
            )
        linked = terminal.invoke(commands.app, ["runs", "--worktrees", "--json"])
        assert "PRIVATE" not in linked.stdout and "risk" not in linked.stdout
        pending = json.loads(linked.stdout)["runs"]
        if queued:
            assert not pending
        else:
            [waiting] = pending
            assert set(waiting) == {"store", "run", "status"}
            assert waiting["status"] == "waiting"
            blocked = terminal.invoke(
                commands.app, ["report", str(run.id), "--store", waiting["store"], "--json"]
            )
            assert blocked.exit_code != 0 and "PRIVATE" not in blocked.stdout
        rows = terminal.invoke(commands.app, ["runs", "--json"])
        assert json.loads(rows.output) == web.Service(project.root, can_approve=False).runs()
        row = json.loads(rows.output)["runs"][0]
        assert row["counts"] is row["goal"] is None and row["label"] == f"Run {run.id}"
        assert "PRIVATE" not in terminal.invoke(commands.app, ["runs"]).output
        for args in (
            ["note", "F1", "--text", "extra"],
            ["dismiss", "F1", "--note", "reason"],
            ["post", "--markdown"],
        ):
            result = terminal.invoke(commands.app, [*args, "--json"])
            assert result.exit_code != 0 and "error" in json.loads(result.output)
            assert "risk" not in result.output
        assert not run.author.exists()
    assert runner.execute(run, ask=Responses())["status"] == "done"
    assert "PRIVATE GOAL" in terminal.invoke(commands.app, ["runs"]).output
    assert terminal.invoke(commands.app, ["note", "F1", "--text", "done"]).exit_code == 0


def test_history_drops_owner_cache_hit_during_handoff(project, monkeypatch):
    from comitia import control, records

    run = prepare(project, goal="PRIVATE")
    assert control.list_runs(project.root)[0]["goal"] == "PRIVATE"
    cached = control._list_state

    def handoff(root, run_id, stamps):
        ledger = records.Ledger(run)
        ledger.data["pending"] = dict(
            id="q", role="lead", prompt="hello", key="k", phase="reply", expires=1
        )
        ledger.save()
        return cached(root, run_id, stamps)

    monkeypatch.setattr(control, "_list_state", handoff)
    assert "PRIVATE" not in json.dumps(control.list_runs(project.root))


def test_cannot_reuse_sealed_exchange_while_synthesis_is_private(project):
    from test_reuse import MINUTES
    from test_synthesis import BUNDLE

    from comitia import plan

    run = prepare(project, BUNDLE)
    assert runner.execute(run, ask=Responses("PRIVATE"))["status"] == "waiting"
    with pytest.raises(plan.PlanError, match="during a private turn"):
        prepare(project, MINUTES, goal=None, source=run.id)


def test_history_skips_unchanged_final_ledgers_but_rechecks_replacements(project, monkeypatch):
    from comitia import control, records, store

    run = prepare(project, goal="PRIVATE")
    assert runner.execute(run, ask=Responses("done"))["status"] == "done"
    ledger = records.Ledger(run)
    reads = []
    read = store.read_json

    def tracked(path):
        if path == ledger.path:
            reads.append(path)
        return read(path)

    monkeypatch.setattr(store, "read_json", tracked)
    assert control.list_runs(project.root)[0]["goal"] == "PRIVATE"
    assert not reads
    ledger.data["pending"] = {}
    ledger.save()
    assert "PRIVATE" not in json.dumps(control.list_runs(project.root))
    assert reads


@pytest.mark.parametrize("command", ["report", "status"])
@pytest.mark.parametrize("as_json", [True, False])
def test_cli_drops_inflight_owner_report_on_private_handoff(project, monkeypatch, command, as_json):
    from typer.testing import CliRunner

    from comitia import commands, records

    spec = PANEL.replace(
        "outputs:",
        "synthesizer: {human: true, inputs: [verdict]}\noutputs:\n"
        "  notes: {source: synthesizer, type: summary, primary: true}",
    )
    run = prepare(project, spec, goal="HIDDEN_GOAL")
    responses = Responses('{"to":["a"],"question":"check"}', "HIDDEN_ANSWER", '{"final":"allowed"}')
    save = records.Ledger.save
    outputs = []

    def handoff(ledger):
        if not ledger.data["pending"] or outputs:
            return save(ledger)
        report = runner.report

        def after_read(folder):
            result = report(folder)
            assert result["goal"] == "HIDDEN_GOAL" and result["outputs"]
            save(ledger)
            return result

        with monkeypatch.context() as patch:
            patch.setattr(runner, "report", after_read)
            args = [command, str(run.id)] + (["--json"] if as_json else [])
            outputs.append(CliRunner().invoke(commands.app, args))

    monkeypatch.setattr(records.Ledger, "save", handoff)
    assert runner.execute(run, ask=responses)["status"] == "waiting"
    assert outputs[0].exit_code != 0
    assert "active request changed" in outputs[0].output
    assert "HIDDEN" not in outputs[0].output


def test_cli_output_holds_the_publication_lock(project, monkeypatch):
    from typer.testing import CliRunner

    from comitia import commands, locking, store

    run = prepare(project)
    run.update_state(status="stopped")
    (run.path / ".handoff").unlink()  # older run
    previous = commands.typer.echo
    seen = []

    def checked(*args, **kwargs):
        with (
            pytest.raises(store.StoreError, match="already owned"),
            locking.exclusive(run.path / ".handoff", wait=False),
        ):
            pytest.fail("handoff could interleave with CLI publication")
        seen.append(True)
        return previous(*args, **kwargs)

    monkeypatch.setattr(commands.typer, "echo", checked)
    result = CliRunner().invoke(commands.app, ["report", str(run.id)])
    assert result.exit_code == 0 and seen


@pytest.mark.parametrize("hosted", [False, True])
def test_version_changes_do_not_reveal_peers_on_cli_resume(project, monkeypatch, hosted):
    from test_scenarios import _installed_version
    from typer.testing import CliRunner

    from comitia import cli, commands, host, plan

    text = DIRECT.replace("reader:", "hidden_role:").replace(
        "exchange:", "  other: {human: true}\nexchange:"
    )
    run = prepare(project, text)
    assert runner.execute(run, ask=Responses("private"))["status"] == "waiting"
    pending = runner.report(run)["pending"]
    _installed_version(monkeypatch, "1.0.2")
    monkeypatch.setattr(cli, "_interactive", lambda: not hosted)
    monkeypatch.setattr(cli, "_prompt_stderr", lambda: not hosted)
    monkeypatch.setattr(cli, "_confirm", lambda question: False)
    monkeypatch.setattr(host, "under_agent", lambda env=None: hosted)
    if hosted:
        monkeypatch.setenv("CODEX_THREAD_ID", "test")
    result = CliRunner().invoke(commands.app, ["resume", str(run.id), "--json"])
    assert result.exit_code == cli.EXIT_NOT_APPROVED
    combined = result.stdout + result.stderr
    assert "1.0.2" in combined and "hidden_role" not in combined
    assert ("--confirm-versions" in combined) == hosted
    assert runner.report(run)["pending"] == pending

    def unavailable(request):
        raise OSError("hidden_role unavailable")

    with pytest.raises(plan.PlanError, match="Preflight refused for private run") as exc:
        service.resume(run, lambda _: pytest.fail("no approval"), preflight=unavailable)
    assert "hidden_role" not in str(exc.value)


def test_worker_preflight_does_not_expose_roles_after_private_approval(project, monkeypatch):
    from comitia import plan

    text = DIRECT.replace("reader:", "hidden_role:").replace(
        "exchange:", "  other: {human: true}\nexchange:"
    )
    run = prepare(project, text)
    assert runner.execute(run, ask=Responses("private"))["status"] == "waiting"
    request = runner.report(run)["pending"]
    service.resume(
        run, lambda _: "terminal", role=request["role"], request_id=request["id"], reply="answer"
    )

    def unavailable(_):
        raise OSError("disk full")

    # The second check is performed by the worker after resume commits.
    revalidate = service.revalidate
    monkeypatch.setattr(service, "revalidate", lambda run: revalidate(run, unavailable))
    with pytest.raises(plan.PlanError, match="Preflight refused for private run") as exc:
        service.execute(run)
    assert "hidden_role" not in str(exc.value)
    assert run.read_state()["reason"] == str(exc.value)


def test_private_version_confirmation_binds_the_exact_seats(project):
    text = PANEL.replace("tool: claude, authority: moderate", "human: true, authority: moderate")
    run = prepare(project, text)
    assert runner.execute(run)["status"] == "waiting"
    versions = iter(["1.0.2", "1.0.0", "1.0.0", "1.0.2"])

    def updated(request):
        report = fake_preflight(request)
        return report.model_copy(
            update={
                "provenance": report.provenance.model_copy(
                    update={"installed_version": next(versions)}
                )
            }
        )

    page = web.Service(project.root, can_approve=True, preflight=updated, spawn=lambda _: None)
    ref = str(run.id)
    changes = page.resumption(ref)["version_changes"]
    assert changes[0] == "claude changed from 1.0.0 to 1.0.2"
    with pytest.raises(ApiError, match="versions changed"):
        page.resume(ref, {"version_changes": changes})
    assert run.read_state()["status"] == "waiting"


def test_compare_discards_both_sides_if_first_run_enters_handoff(project, monkeypatch):
    first = prepare(project, DIRECT.replace("tool: claude", "human: true"), goal="not for peers")
    second = prepare(project)
    page = web.Service(project.root, can_approve=True)

    def handoff(_):
        assert runner.execute(first, ask=Responses())["status"] == "waiting"
        return []

    monkeypatch.setattr(page, "_lineage", handoff)
    with pytest.raises(ApiError, match="pending request"):
        page.compare(str(first.id), str(second.id))


def test_status_reads_capture_once_and_missing_capture_hides_name(project, monkeypatch):
    from pathlib import Path

    from comitia import plan

    run = prepare(
        project,
        DIRECT.replace("tool: claude", "human: true"),
        material=[project.write("private-name.md", "text")],
    )
    copy = next(run.material.iterdir())
    read = Path.read_bytes
    reads = []

    def count(path):
        if path == copy:
            reads.append(path)
        return read(path)

    monkeypatch.setattr(Path, "read_bytes", count)
    page = web.Service(project.root, can_approve=True)
    assert page.run(str(run.id))["html"] is None
    assert reads == [copy]
    assert runner.execute(run, ask=Responses())["status"] == "waiting"
    copy.unlink()
    for action in (
        lambda: service.preview_resume(run),
        lambda: service.resume(run, lambda _: "approved"),
    ):
        with pytest.raises(plan.PlanError, match="read captured material") as exc:
            action()
        assert "private-name" not in str(exc.value)


def test_background_worker_does_not_print_the_pending_prompt(project, monkeypatch):
    from typer.testing import CliRunner

    from comitia import commands

    run = prepare(
        project,
        DIRECT.replace("exchange:", "  other: {human: true}\nexchange:"),
        goal="PRIVATE_TASK",
    )
    monkeypatch.setattr(
        service,
        "execute",
        lambda folder, cancel: runner.execute(folder, cancel=cancel, ask=Responses("answer")),
    )
    result = CliRunner().invoke(commands.app, ["execute", str(run.id)])
    assert result.exit_code == 0, result.output
    assert "PRIVATE_TASK" in runner.report(run)["pending"]["prompt"]
    assert result.output == ""


def test_cli_history_rechecks_owner_before_publication(project, monkeypatch):
    from typer.testing import CliRunner

    from comitia import commands, control

    run = prepare(project, DIRECT.replace("tool: claude", "human: true"), goal="OWNER_ONLY")
    read = control.list_runs

    def handoff(root):
        rows = read(root)
        assert rows[0]["goal"] == "OWNER_ONLY"
        assert runner.execute(run)["status"] == "waiting"
        return rows

    monkeypatch.setattr(control, "list_runs", handoff)
    result = CliRunner().invoke(commands.app, ["runs", "--json"])
    assert result.exit_code == 1
    assert "OWNER_ONLY" not in result.output
    assert "changed" in json.loads(result.output)["error"]
