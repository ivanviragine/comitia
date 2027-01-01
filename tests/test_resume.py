"""Resume the approved schedule. Never duplicate accepted work."""

import pytest
from test_binding import DIRECT
from test_runner import Responses, prepare

from comitia import plan, records, runner, service, store


def test_concurrent_approvers(project):
    folder = prepare(project, DIRECT.replace("tool: claude", "human: true"))
    runner.execute(folder, ask=Responses())

    def approve(policy):
        with pytest.raises(store.StoreError, match="owned"):
            service.resume(folder, lambda p: "user")
        return "user"

    service.resume(folder, approve)
    with pytest.raises(plan.PlanError):
        service.resume(folder, approve)


@pytest.mark.parametrize("status", ["running", "starting", "done"])
def test_no_running_or_finished_resume(project, status):
    import os

    folder = prepare(project)
    folder.update_state(status=status, pid=os.getpid())
    with pytest.raises(plan.PlanError):
        service.resume(folder, lambda p: "user")


def test_interrupted_agent_request_stays_uncertain(project):
    folder = prepare(project)
    ledger = records.Ledger(folder)
    ledger.begin("response-reader", "reader", "response", 2)
    assert runner.execute(folder, ask=Responses())["status"] == "failed"
    assert "uncertain" in folder.read_state()["reason"]


def test_stricter_approval_required(project):
    folder = prepare(project)
    folder.update_state(status="stopped")
    project.write(".comitia.yml", "approval: strict")
    seen = []
    with pytest.raises(plan.PlanError):
        service.resume(folder, lambda policy: seen.append(policy) or "")
    assert seen == ["strict"] and folder.read_state()["status"] == "stopped"


@pytest.mark.parametrize("status", ["stopped", "failed", "waiting", "interrupted"])
def test_resume_clears_previous_reason_before_dispatch(project, status):
    from comitia import web

    folder = prepare(project)
    folder.update_state(status=status, reason="Prior stop", ended=store.now(), pid=123)
    page = web.Service(project.root, can_approve=False)
    assert runner.report(folder)["reason"] == "Prior stop"
    service.resume(folder, lambda policy: "terminal")
    state = folder.read_state()
    assert state["status"] == "starting"
    assert state["reason"] is state["ended"] is state["pid"] is None

    def inspect_running(cancel):
        report = page.run(str(folder.id))
        assert report["status"] == "running" and report["reason"] is None
        return "resumed"

    assert runner.execute(folder, ask=Responses(inspect_running))["status"] == "done"


def test_strict_resume_survives_a_later_change_to_host(project):
    from test_claims import CLAIM, REVIEW

    from comitia import api, web

    path = project.root / "PRD.md"
    spec = api.parse(REVIEW.replace("tool: claude", "human: true"))
    p, inputs = api.check(project.root, "review", spec, [path])
    token = api.present(p, inputs, lambda text: None)
    run = api.start(p, inputs, token, lambda policy: policy)
    assert api.execute(run)["status"] == "waiting"
    assert p.approval == "none"
    project.write(".comitia.yml", "approval: strict")
    api.resume(run, lambda policy: policy)
    assert api.execute(run)["status"] == "waiting"
    project.write(".comitia.yml", "approval: host")
    page = web.Service(project.root, can_approve=True)
    assert page.run(str(run.id))["can_approve"]
    pending = api.report(run)["pending"]
    api.resume(
        run,
        lambda policy: policy if policy == "strict" else "",
        request_id=pending["id"],
        role=pending["role"],
        reply=CLAIM,
    )
    assert api.execute(run)["status"] == "done"
    assert api.report(run)["approval"] == "strict"
    child, _ = api.check(project.root, "review", spec, [path], prior=run.id)
    assert child.approval == "strict"


def test_stricter_start_is_inherited_by_a_new_synthesizer(project):
    from conftest import fake_preflight
    from test_reuse import MINUTES

    from comitia import api

    p, inputs = api.check(
        project.root, "opinion", api.parse(DIRECT), [], goal="read", preflight=fake_preflight
    )
    token = api.present(p, inputs, lambda text: None)
    project.write(".comitia.yml", "approval: strict")
    run = api.start(p, inputs, token, lambda policy: policy)
    assert runner.execute(run, ask=Responses("answer"))["status"] == "done"
    project.write(".comitia.yml", "approval: none")
    child, _ = api.check(project.root, "rewrite", api.parse(MINUTES), [], source=run.id)
    assert child.approval == "strict"


def test_stricter_source_after_child_approval_refuses_dispatch(project):
    from test_reuse import MINUTES

    from comitia import api

    source = prepare(project)
    runner.execute(source, ask=Responses("answer"))
    checked, inputs = api.check(project.root, "summary", api.parse(MINUTES), [], source=source.id)
    child = api.start(checked, inputs, api.present(checked, inputs, lambda text: None), lambda p: p)
    source.update_state(approval="strict")
    with pytest.raises(plan.PlanError, match="approval changed"):
        service.revalidate(child)
    assert not records.Ledger(child).data["calls"]


@pytest.mark.parametrize(
    ("choice", "attempts", "status"),
    [("retry", 2, "done"), ("skip", 2, "partial"), ("skip", 1, "partial")],
)
def test_uncertain_recovery(project, choice, attempts, status):
    folder = prepare(project, DIRECT + f"attempts: {attempts}\n")
    ledger = records.Ledger(folder)
    ledger.begin("response-reader", "reader", "response", attempts)
    folder.update_state(status="running", pid=None)
    data = runner.report(folder)
    assert "resume" not in data["actions"] and "skip_uncertain" in data["actions"]
    assert ("retry_uncertain" in data["actions"]) == (attempts > 1)
    assert "answer from reader" in data["recovery"]
    with pytest.raises(plan.PlanError, match="Uncertain"):
        service.resume(folder, lambda p: "terminal")
    if attempts == 1:
        with pytest.raises(plan.PlanError, match="No attempts"):
            service.resume(folder, lambda p: "terminal", uncertain="retry")
    with pytest.raises(plan.PlanError, match="Approval"):
        service.resume(folder, lambda p: "", uncertain=choice)
    assert records.Ledger(folder).uncertain(records.verify(folder)[0]) == ["response-reader"]
    service.resume(folder, lambda p: "terminal", uncertain=choice)
    script = Responses("confirmed")
    assert runner.execute(folder, ask=script)["status"] == status
    assert len(script.prompts) == (choice == "retry")
    assert records.Ledger(folder).data["calls"]["response-reader"]["attempts"] == 1 + len(
        script.prompts
    )


def test_recovery_hides_delphi_respondents(project):
    from test_delphi import DELPHI, build

    folder = build(project, DELPHI)
    records.Ledger(folder).begin("estimate-1-secret", "secret", "estimate", 1)
    folder.update_state(status="running", pid=None)
    data = runner.report(folder)
    assert not any(c.isdigit() for c in data["recovery"])
    assert "secret" not in data["recovery"] and "retry_uncertain" not in data["actions"]


def test_finished_reader_no_longer_needs_to_be_installed(project):
    from test_synthesis import BUNDLE

    run = prepare(project, BUNDLE)
    assert runner.execute(run, ask=Responses("paid turn"))["status"] == "waiting"
    request = runner.report(run)["pending"]

    def removed(_):
        pytest.fail("preflight of a completed seat")

    assert not service.preview_resume(run, preflight=removed)["refusals"]
    service.resume(
        run,
        lambda _: "user",
        preflight=removed,
        role=request["role"],
        request_id=request["id"],
        reply='{"choice":"a","steps":"b","minutes":"c"}',
    )
    service.revalidate(run, removed)
    assert runner.execute(run, ask=Responses())["status"] == "done"


def test_resume_checks_required_capabilities_but_accepts_a_new_build(project):
    from conftest import fake_preflight

    run = prepare(project)
    run.update_state(status="stopped")

    def updated(req):
        report = fake_preflight(req)
        version = report.provenance.model_copy(update={"installed_version": "1.0.1"})
        return report.model_copy(update={"provenance": version})

    def changed_access(req):
        return updated(req).model_copy(update={"restrictions": ()})

    def removed(_):
        raise OSError("tool uninstalled")

    assert service.preview_resume(run, preflight=changed_access)["refusals"]
    assert service.preview_resume(run, preflight=removed)["refusals"]
    shown = []
    service.resume(run, lambda _: "user", preflight=updated, show_changes=shown.extend)
    assert shown == ["reader (claude) changed from 1.0.0 to 1.0.1"]
    service.revalidate(run, fake_preflight)
    assert runner.execute(run, ask=Responses("paid turn"))["status"] == "done"


def test_late_reply_keeps_its_id_through_approval(project, monkeypatch):
    import time

    run = prepare(project, DIRECT.replace("tool: claude", "human: true"))
    assert runner.execute(run, ask=Responses())["status"] == "waiting"
    pending = runner.report(run)["pending"]
    assert "expires" not in pending
    ledger = records.Ledger(run)
    ledger.data["pending"]["expires"] = time.time() - 86400
    ledger.save()

    def approve(_):
        later = time.time() + 86400
        monkeypatch.setattr(time, "time", lambda: later)
        return "user"

    service.resume(run, approve, role="reader", request_id=pending["id"], reply="late")
    assert runner.execute(run, ask=Responses())["status"] == "done"
    assert "late" in run.report_md.read_text()


def test_competing_worker_cannot_record_a_startup_failure(project, monkeypatch):
    run = prepare(project)
    run.update_state(approved_via="user")
    monkeypatch.setattr(service, "revalidate", lambda _: pytest.fail("preflight without lease"))
    with records.lease(run), pytest.raises(store.StoreError, match="owned"):
        service.execute(run)
    assert run.read_state()["status"] == "starting"


def test_committed_response_survives_interruption_during_usage_lookup(project, monkeypatch):
    run = prepare(project)

    def interrupt(**kwargs):
        raise OSError("stopped during accounting")

    monkeypatch.setattr(runner.usage, "record", interrupt)
    assert runner.execute(run, ask=Responses("paid answer"))["status"] == "failed"
    ledger = records.Ledger(run)
    assert not ledger.uncertain(records.verify_plan(run))
    assert next(iter(ledger.data["calls"].values()))["value"] == "paid answer"
    service.resume(run, lambda _: "user")
    assert runner.execute(run, ask=Responses())["status"] == "done"


def test_rejected_answer_is_durable_before_accounting(project, monkeypatch):
    from test_claims import REVIEW

    run = prepare(project, REVIEW)

    def interrupt(**kwargs):
        raise OSError("stopped during accounting")

    monkeypatch.setattr(runner.usage, "record", interrupt)
    assert runner.execute(run, ask=Responses("malformed"))["status"] == "failed"
    ledger = records.Ledger(run)
    assert not ledger.uncertain(records.verify_plan(run))
    call = next(iter(ledger.data["calls"].values()))
    assert call["failure_code"] == "invalid_output" and len(call["sessions"]) == 1


def test_unreadable_capture_becomes_a_resumable_startup_failure(project):
    path = project.root / "PRD.md"
    run = prepare(project, material=[path])
    run.update_state(approved_via="user")
    captured = next(run.material.iterdir())
    captured.unlink()
    with pytest.raises(plan.PlanError, match="read captured material"):
        service.execute(run, ask=Responses())
    assert run.read_state()["status"] == "failed"
    assert captured.name not in run.read_state()["reason"]
    captured.write_bytes(path.read_bytes())
    assert not service.preview_resume(run)["refusals"]


def test_later_turn_records_new_build_and_continues(project, monkeypatch):
    from test_delphi import build, enforced
    from test_synthesis import BUNDLE

    run = build(project, BUNDLE.replace("human: true", "tool: claude"))
    replies = Responses("advice", '{"choice":"yes","steps":"try","minutes":"done"}')

    def changed(request):
        report = enforced(request)
        if replies.prompts:
            return report.model_copy(
                update={
                    "provenance": report.provenance.model_copy(
                        update={"installed_version": "1.1.0"}
                    )
                }
            )
        return report

    monkeypatch.setattr(service.api, "preflight", changed)
    state = runner.execute(run, ask=replies)
    assert state["status"] == "done" and len(replies.prompts) == 2
    session = records.Ledger(run).data["calls"]["synthesis"]["sessions"][0]
    assert session["installed_version"] == "1.1.0"


def test_worker_preflight_keeps_its_lease_visible_past_the_grace_period(project):
    import os

    from comitia import control

    run = prepare(project)
    run.update_state(started="2020-01-01T00:00:00+00:00")

    def during_start(folder):
        state = folder.read_state()
        assert state["pid"] == os.getpid()
        assert control.current_status(state) == "starting"
        assert state["stop_token"]

    assert runner.execute(run, ask=Responses("ok"), before_start=during_start)["status"] == "done"


def test_stop_during_startup_never_opens_human_turn(project):
    from comitia import control

    run = prepare(project, DIRECT.replace("tool: claude", "human: true"))
    assert runner.execute(run, before_start=control.stop)["status"] == "stopped"
    assert records.Ledger(run).data["pending"] is None


def test_initialization_failure_clears_embedded_worker_identity(project, monkeypatch):
    run = prepare(project)

    def fail(*args):
        raise OSError("transient read failure")

    monkeypatch.setattr(runner, "Runner", fail)
    with pytest.raises(OSError):
        runner.execute(run, before_start=lambda _: None)
    state = run.read_state()
    assert state["status"] == "failed" and state["pid"] is state["stop_token"] is None


def test_cleanup_does_not_mask_startup_failure(project, monkeypatch):
    run = prepare(project)

    def fail(*args):
        def unavailable(*args, **kwargs):
            raise store.StoreError("state unavailable")

        monkeypatch.setattr(store.RunFolder, "update_state", unavailable)
        raise OSError("original startup error")

    monkeypatch.setattr(runner, "Runner", fail)
    with pytest.raises(OSError, match="original startup error"):
        runner.execute(run, before_start=lambda _: None)


@pytest.mark.parametrize("failed", [True, False])
def test_stop_during_version_probe_does_not_use_an_attempt(project, monkeypatch, failed):
    import threading

    from conftest import fake_preflight

    run = prepare(project)
    cancel = threading.Event()

    def probe(request):
        cancel.set()
        if failed:
            raise OSError("probe stopped")
        return fake_preflight(request)

    monkeypatch.setattr(service.api, "preflight", probe)
    ask = Responses("must not dispatch")
    assert runner.execute(run, ask=ask, cancel=cancel)["status"] == "stopped"
    assert not ask.prompts and not records.Ledger(run).data["calls"]


def test_stop_during_final_route_check_keeps_unused_attempt(project, monkeypatch):
    import threading

    from comitia import capacity

    run = prepare(project)
    cancel = threading.Event()
    monkeypatch.setattr(capacity, "check_route", lambda *_: cancel.set())
    ask = Responses("must not dispatch")
    assert runner.execute(run, ask=ask, cancel=cancel)["status"] == "stopped"
    assert not ask.prompts and not records.Ledger(run).data["calls"]


def test_stop_during_failed_preflight_is_stopped(project, monkeypatch):
    from comitia import control

    run = prepare(project)
    run.update_state(approved_via="test")

    def stop_then_refuse(folder):
        control.stop(folder)
        raise plan.PlanError("version changed")

    monkeypatch.setattr(service, "revalidate", stop_then_refuse)
    state = service.execute(run, ask=Responses())
    assert state["status"] == "stopped" and not state["pid"]
    assert not records.Ledger(run).data["calls"]


def test_lost_ledger_cannot_repeat_paid_work(project):
    run = prepare(project, DIRECT.replace("exchange:", "  other: {human: true}\nexchange:"))
    calls = Responses("first answer")
    assert runner.execute(run, ask=calls)["status"] == "waiting"
    ledger = records.Ledger(run).path
    ledger.unlink()

    with pytest.raises(plan.PlanError, match=r"records\.json"):
        service.preview_resume(run)
    with pytest.raises(plan.PlanError, match=r"records\.json"):
        service.resume(run, lambda _: pytest.fail("no approval"))
    # A worker can also lose the file after an otherwise valid approval.
    run.update_state(status="starting")
    with pytest.raises(plan.PlanError, match=r"records\.json"):
        runner.execute(run, ask=calls)
    assert len(calls.prompts) == 1 and not ledger.exists()


def test_legacy_provider_list_and_isolated_writer_resume_with_launch_key(project):
    from uuid import uuid4

    from test_delphi import enforced
    from test_synthesis import BUNDLE

    from comitia import contract, integration

    key = uuid4().hex
    spec = contract.parse(BUNDLE.replace("human: true", "tool: claude"))
    p, inputs = plan.bind(
        project.root,
        "sample",
        spec,
        [project.root / "PRD.md"],
        goal="go",
        origin="example",
        launch_key=key,
        preflight=enforced,
    )
    writer = p.seat("synthesizer")
    writer.folder = "own"
    writer.restrictions["reads_outside_workspace"] = "enforced"
    writer.reads = "only its own folder and the inputs provided for this role"
    p.providers = ["anthropic"]
    p.approval = "host"
    p.plan_id = plan._hash(p)
    run = service.start(p, inputs, p.plan_id, lambda _: "terminal")
    ledger = records.Ledger(run)
    ledger.begin("response-analyst", "analyst", "response", 2)
    ledger.finish("response-analyst", value="captured advice")
    run.update_state(status="stopped")
    probes = []

    def probe(req):
        probes.append(req)
        return enforced(req)

    assert integration.lookup(project.root, key).id == run.id
    service.resume(run, lambda _: "terminal", preflight=probe)
    assert len(probes) == 1 and records.verify_plan(run).plan_id == p.plan_id
    final = Responses('{"choice":"yes","steps":"try","minutes":"done"}')
    assert runner.execute(run, ask=final)["status"] == "done"
    assert len(final.prompts) == 1 and "captured advice" in final.prompts[0]
