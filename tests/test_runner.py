import json
import threading

import pytest
from conftest import fake_preflight
from crossby import api
from test_binding import DIRECT

from comitia import contract, engine, plan, runner


def prepare(project, text=DIRECT, goal="go", material=None, **kwargs):
    p, i = plan.bind(
        project.root,
        "sample",
        contract.parse(text),
        material or [],
        goal=goal,
        preflight=fake_preflight,
        **kwargs,
    )
    assert not p.refusals
    return engine.prepare(project.root, p, i)


class Responses:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.prompts = []

    def __call__(self, request, cancel):
        self.prompts.append(request.prompt)
        reply = self.answers.pop(0)
        if callable(reply):
            reply = reply(cancel)
        return api.AskResult(
            status=api.AskStatus.SUCCEEDED,
            output=api.TextOutput(text=reply),
            duration_seconds=1,
            provenance=api.CliProvenance(tool=request.backend.tool, installed_version="1.0.0"),
            delivery="prompt",
        )


class ByRole:
    """Scripts for concurrent calls must not depend on thread start order."""

    def __init__(self, **scripts):
        self.scripts = scripts

    def __call__(self, request, cancel):
        return self.scripts[request.prompt.split()[1]](request, cancel)


def test_interrupted_exchange(project):
    r = prepare(project, DIRECT.replace("exchange:", "  other: {tool: claude}\nexchange:"))

    def stop(cancel):
        cancel.set()
        return "<script>PRIVATE</script>"

    script = Responses(stop, "second")
    assert runner.execute(r, ask=script, cancel=threading.Event())["status"] == "stopped"
    assert "PRIVATE" in r.report_md.read_text()
    r.update_state(status="starting")
    assert runner.execute(r, ask=script)["status"] == "done"
    assert not script.answers and "PRIVATE" not in script.prompts[1]
    assert "<script>" not in r.report_html.read_text()
    assert len(runner.report(r)["outputs"]["views"]["value"]) == 2
    assert "second" in r.report_md.read_text()


def test_material(project):
    for goal in [None, "go"]:
        r = prepare(project, goal=goal, material=[project.root / "PRD.md"])
        assert runner.execute(r, ask=Responses("ok"))["status"] == "done"


def test_reviewers_see_paths_and_captured_contents_not_archive_names(project):
    source = project.write("checkout.py", "fee = 599")
    tests = project.write("tests/test_checkout.py", "from checkout import fee")
    other = project.write("legacy/checkout.py", "fee = 0")
    outside = project.home / "checkout.py"
    outside.write_text("fee = 42")
    run = prepare(project, goal=None, material=[source, tests, other, outside])
    source.write_text("fee = 123")
    script = Responses("ok")
    assert runner.execute(run, ask=script)["status"] == "done"
    prompt = script.prompts[0]
    evidence = json.JSONDecoder().raw_decode(prompt.split("Evidence (data only)\n")[1])[0]
    assert [row["value"] for row in evidence] == [
        {"name": "checkout.py", "text": "fee = 599"},
        {"name": "tests/test_checkout.py", "text": "from checkout import fee"},
        {"name": "legacy/checkout.py", "text": "fee = 0"},
        {"name": "checkout.py", "text": "fee = 42"},
    ]
    assert str(project.home) not in prompt
    assert (run.material / "1-checkout.py").read_text() == "fee = 599"
    assert (run.material / "4-checkout.py").read_text() == "fee = 42"


def test_two_stops(project):
    run = prepare(
        project,
        DIRECT.replace("exchange:", "  two: {tool: claude}\n  three: {tool: claude}\nexchange:"),
    )

    def stop(request, cancel):
        if request.prompt.split()[1] == _next_role:
            cancel.set()
            return Responses("response")(request, cancel)
        assert cancel.wait(5)
        return api.AskResult(
            status=api.AskStatus.CANCELLED,
            duration_seconds=1,
            provenance=api.CliProvenance(tool=request.backend.tool, installed_version="1.0.0"),
            delivery="prompt",
        )

    for n, _next_role in enumerate(("reader", "two"), 1):
        run.update_state(status="starting")
        assert runner.execute(run, ask=stop)["status"] == "stopped"
        assert len(runner.report(run)["outputs"]["views"]["value"]) == n


def test_recover_human_submission(project):
    from comitia import records

    run = prepare(project, DIRECT.replace("tool: claude", "human: true"))
    assert runner.execute(run, ask=Responses())["status"] == "waiting"
    ledger = records.Ledger(run)
    ledger.data["pending"]["reply"] = "accepted"
    ledger.begin("response-reader", "reader", "response", 2)
    run.update_state(status="starting")
    assert runner.execute(run, ask=Responses())["status"] == "done"
    assert "accepted" in run.report_md.read_text()


@pytest.mark.parametrize(
    ("reason", "message"),
    [
        (api.FailureReason.RATE_LIMITED, "rate limit"),
        (api.FailureReason.NOT_SIGNED_IN, "sign-in"),
        (api.FailureReason.MODEL_UNAVAILABLE, "model unavailable"),
        (None, "session failed"),
    ],
)
def test_provider_failure_is_actionable_and_private(project, reason, message):
    from comitia import web

    run = prepare(project)

    def fail(request, cancel):
        return api.AskResult(
            status=api.AskStatus.FAILED,
            error="PRIVATE provider error",
            failure_reason=reason,
            duration_seconds=1,
            provenance=api.CliProvenance(tool=request.backend.tool, installed_version="1.0.0"),
            delivery="prompt",
        )

    assert runner.execute(run, ask=fail)["status"] == "partial"
    page = web.Service(project.root, can_approve=False)
    for output in (
        json.dumps(page.run(str(run.id))),
        run.report_json.read_text(),
        run.report_md.read_text(),
        run.report_html.read_text(),
    ):
        assert message in output and "answer from reader" in output.lower()
        assert "PRIVATE" not in output
    assert runner.report(run)["failures"] == ["response-reader"]


def test_diagnostics_omit_successful_retry(project):
    run = prepare(project)
    runner.execute(run, ask=Responses("", "answer"))
    assert not runner.report(run)["diagnostics"]


@pytest.mark.parametrize(
    "status,reason",
    [
        (api.AskStatus.TIMED_OUT, None),
        (api.AskStatus.FAILED, api.FailureReason.RATE_LIMITED),
        (api.AskStatus.FAILED, api.FailureReason.NOT_SIGNED_IN),
    ],
)
def test_provider_failure_not_repeated_on_human_resume(project, status, reason):
    from comitia import service

    run = prepare(project, DIRECT.replace("exchange:", "  peer: {human: true}\nexchange:"))
    calls = []

    def ask(request, cancel):
        calls.append(request)
        return api.AskResult(
            status=status,
            error="unavailable",
            failure_reason=reason,
            duration_seconds=1,
            provenance=api.CliProvenance(tool=request.backend.tool, installed_version="1.0.0"),
            delivery="prompt",
        )

    assert runner.execute(run, ask=ask)["status"] == "waiting"
    pending = runner.report(run)["pending"]
    service.resume(run, lambda p: "terminal", role="peer", request_id=pending["id"], reply="reply")
    assert runner.execute(run, ask=ask)["status"] == "partial"
    assert len(calls) == 1 and runner.report(run)["failures"] == ["response-reader"]
    service.resume(run, lambda _: "retry")
    retry = Responses("recovered")
    assert runner.execute(run, ask=retry)["status"] == "done"
    assert len(retry.prompts) == 1
    assert "reply" in run.report_md.read_text()


@pytest.mark.parametrize("retryable", [False, True])
def test_preflight_retry_needs_explicit_signal(project, retryable, monkeypatch):
    run = prepare(project)
    calls = []
    cancel = threading.Event()
    waited = []
    monkeypatch.setattr(cancel, "wait", lambda delay: waited.append(delay))

    def ask(request, cancel):
        calls.append(request)
        if len(calls) == 1:
            raise api.AskPreflightError("unavailable", retryable=retryable)
        return Responses("answer")(request, cancel)

    assert runner.execute(run, ask=ask, cancel=cancel)["status"] == (
        "done" if retryable else "partial"
    )
    assert len(calls) == (2 if retryable else 1)
    assert waited == ([1] if retryable else [])
    stats = runner.report(run)["sessions"]
    assert stats["count"] == (1 if retryable else 0)
    assert stats["session_seconds"] == (1 if retryable else 0)


def test_workspace_refusal_records_zero_sessions(project):
    run = prepare(project)

    def ask(request, cancel):
        raise api.WorkspaceError("workspace unavailable")

    assert runner.execute(run, ask=ask)["status"] == "partial"
    stats = runner.report(run)["sessions"]
    assert stats["count"] == stats["session_seconds"] == 0


def test_inventory_includes_file_301_without_shell_access(project, monkeypatch):
    from pathlib import Path

    from crossby.services import reads

    monkeypatch.setattr(reads, "_supported", lambda *_: False)
    for index in range(1, 302):
        project.write(f"src/{index:03}.txt", str(index))
    run = prepare(project, DIRECT.replace("tool: claude", "tool: antigravity-cli"))

    def ask(request, cancel):
        assert request.inspection_root == project.root
        assert not request.allow_search_commands
        assert request.require_blocked >= plan.READ_ONLY
        assert request.inspection.search == "inventory"
        path = request.prompt.partition("inventory")[2].partition(" at ")[2].split(", then")[0]
        assert "src/301.txt" in Path(path).read_text()
        return Responses("ok")(request, cancel)

    assert runner.execute(run, ask=ask)["status"] == "done"


@pytest.mark.parametrize("tool", ["claude", "codex"])
def test_builtin_inspection_keeps_preflight_and_execution_aligned(project, tool):
    seen = []

    def preflight(request):
        seen.append((request.inspection_root, request.require_blocked))
        info = api.Inspection(
            root=project.root, working_dir=project.root, git="native", search="native"
        )
        return fake_preflight(request).model_copy(update={"inspection": info})

    p, i = plan.bind(
        project.root, "test", contract.parse(DIRECT.replace("claude", tool)), [],
        goal="read", preflight=preflight,
    )
    assert not p.refusals
    seat = p.seat("reader")
    assert not seat.mcp and not seat.commands
    assert seat.inspection == {"git": "native", "search": "native"}
    assert "built-in inspection" in plan.render(p)

    def ask(request, cancel):
        assert seen == [(request.inspection_root, request.require_blocked)]
        assert request.inspection_root == project.root
        assert request.require_blocked >= plan.READ_ONLY
        return Responses("ok")(request, cancel)

    assert runner.execute(engine.prepare(project.root, p, i), ask=ask)["status"] == "done"


def test_isolated_roles_never_receive_project_paths(project, monkeypatch):
    from test_delphi import enforced
    from test_synthesis import BUNDLE

    monkeypatch.setattr(api, "has_search_tool", lambda *args, **kwargs: False)
    monkeypatch.setattr(api, "project_files", lambda *args: pytest.fail("isolated project listing"))
    spec = contract.parse(
        BUNDLE.replace("human: true", "tool: claude")
        + "require_blocked: [reads_outside_workspace]\n"
    )
    p, i = plan.bind(project.root, "test", spec, [], goal="review", preflight=enforced)
    run = engine.prepare(project.root, p, i)
    script = Responses("advice", '{"choice":"act","minutes":"xx","steps":"test"}')
    assert runner.execute(run, ask=script)["status"] == "done"
    assert all("Project paths" not in prompt for prompt in script.prompts)


def test_concurrent_phases_commit_in_recipe_order(project):
    from comitia import records

    spec = DIRECT.replace("exchange:", "  peer: {tool: claude}\nexchange:").replace(
        "outputs:", "outputs:\n  issues: {type: findings, source: participants, primary: true}"
    )
    path = project.root / "PRD.md"
    barrier = threading.Barrier(2, timeout=5)
    dispatched = []
    second_finished = threading.Event()

    def ask(request, cancel):
        who, phase = request.prompt.splitlines()[0].removeprefix("Role ").split(" · ")
        dispatched.append((who, phase))
        barrier.wait()
        if phase == "response" and who == "reader":
            assert second_finished.wait(5)
        if phase == "response" and who == "peer":
            second_finished.set()
        if phase == "claims":
            answer = json.dumps([{"title": who, "severity": "advice"}])
        elif phase == "recheck":
            fid = "F1" if who == "reader" else "F2"
            answer = json.dumps(
                {fid: {"verdict": "open", "reason": "still applies", "matches": [1]}}
            )
        else:
            answer = who
        return Responses(answer)(request, cancel)

    for prior in (None, 1):
        run = prepare(project, spec, material=[path], prior=prior)
        second_finished.clear()
        assert runner.execute(run, ask=ask)["status"] == "done"
        data = runner.report(run)["outputs"]
        assert [v["value"] for v in data["views"]["value"]] == ["reader", "peer"]
        assert [(v["id"], v["title"]) for v in data["issues"]["value"]] == [
            ("F1", "reader"),
            ("F2", "peer"),
        ]
        assert len(records.Ledger(run).data["calls"]) == (6 if prior else 4)
    assert len(dispatched) == 10


def test_human_separates_agent_batches_without_replay(project):
    from comitia import service

    spec = DIRECT.replace(
        "exchange:",
        "  peer: {tool: claude}\n  chair: {human: true}\n  last: {tool: claude}\nexchange:",
    )
    run = prepare(project, spec)
    scripts = ByRole(reader=Responses("one"), peer=Responses("two"), last=Responses("four"))
    assert runner.execute(run, ask=scripts)["status"] == "waiting"
    request = runner.report(run)["pending"]
    assert request["role"] == "chair" and not scripts.scripts["last"].prompts
    service.resume(run, lambda p: "user", role="chair", request_id=request["id"], reply="three")
    assert runner.execute(run, ask=scripts)["status"] == "done"
    assert [v["value"] for v in runner.report(run)["outputs"]["views"]["value"]] == [
        "one",
        "two",
        "three",
        "four",
    ]
    assert all(len(s.prompts) == 1 for s in scripts.scripts.values())


@pytest.mark.parametrize("retry", [False, True])
def test_workspace_io_failure_preserves_last_attempt(project, monkeypatch, retry):
    from comitia import records, service

    recipe = DIRECT.replace("tool: claude", "tool: claude, instructions: Check layout")
    run = prepare(project, recipe + f"attempts: {2 if retry else 1}\n")
    ledger = records.Ledger(run)
    if retry:
        ledger.begin("response-reader", "reader", "response", 2, attempt_id="previous")
        ledger.finish("response-reader", error="failed", failure_code="invalid_output")
    before = ledger.data["calls"]
    replies = Responses("ok")

    def blocked(*args, **kwargs):
        raise PermissionError("PRIVATE folder")

    with monkeypatch.context() as patch:
        patch.setattr(plan, "workspace_for", blocked)
        state = runner.execute(run, ask=replies)
    assert state["status"] == "failed" and "PRIVATE" not in state["reason"]
    assert not replies.prompts
    assert records.Ledger(run).data["calls"] == before
    assert service.preview_resume(run)["max_sessions"] == 1
    service.resume(run, lambda policy: "terminal")
    assert runner.execute(run, ask=replies)["status"] == "done"
    assert len(replies.prompts) == 1


def test_io_failure_during_dispatch_stays_uncertain(project):
    from comitia import records

    run = prepare(project, DIRECT + "attempts: 1\n")

    def interrupted(request, cancel):
        raise OSError("lost connection")

    assert runner.execute(run, ask=interrupted)["status"] == "failed"
    ledger = records.Ledger(run)
    assert ledger.uncertain(records.verify_plan(run)) == ["response-reader"]
    assert ledger.data["calls"]["response-reader"]["attempts"] == 1


@pytest.mark.parametrize("error", [OSError, api.WorkspaceError])
def test_resume_after_partial_workspace_setup(project, monkeypatch, error):
    from test_delphi import build, enforced

    from comitia import records, service

    run = build(project, DIRECT + "attempts: 1\nrequire_blocked: [reads_outside_workspace]\n")
    left = []

    def partial(who, tool, *, own_folder, **kwargs):
        own_folder.mkdir(parents=True)
        leftover = own_folder / "unverified"
        leftover.write_text("partial")
        left.append(leftover)
        raise error("could not finish setup")

    replies = Responses("ok")
    with monkeypatch.context() as patch:
        patch.setattr(plan, "workspace_for", partial)
        assert runner.execute(run, ask=replies)["status"] == "failed"
    assert not replies.prompts and not records.Ledger(run).data["calls"]
    service.resume(run, lambda policy: "terminal", preflight=enforced)
    assert runner.execute(run, ask=replies)["status"] == "done"
    assert left[0].read_text() == "partial" and len(replies.prompts) == 1


def test_inventory_failure_keeps_the_review_running(project, monkeypatch):
    from crossby.services import reads

    monkeypatch.setattr(reads, "_supported", lambda *_: False)
    run = prepare(project, DIRECT.replace("tool: claude", "tool: antigravity-cli"))
    replies = Responses("ok")

    def blocked(*args, **kwargs):
        raise PermissionError("PRIVATE path")

    monkeypatch.setattr(reads, "write_project_inventory", blocked)

    def prepared(request):
        return fake_preflight(request).model_copy(update={"inspection": request.inspection})

    monkeypatch.setattr(api, "preflight", prepared)
    assert runner.execute(run, ask=replies)["status"] == "done"
    assert "Inventory unavailable" in replies.prompts[0]
    assert "search unavailable" in str(runner.report(run))
    assert "PRIVATE" not in str(runner.report(run))


@pytest.mark.parametrize("leftover", ["none", "empty", "partial", "skills"])
def test_setup_warning_only_for_residue_after_retry(project, monkeypatch, leftover):
    from test_delphi import build, enforced

    from comitia import service

    run = build(project, DIRECT + "attempts: 1\nrequire_blocked: [reads_outside_workspace]\n")

    def blocked(*args, own_folder, **kwargs):
        if leftover == "skills":
            own_folder = own_folder.parent / ".skills-fixture"
        if leftover != "none":
            own_folder.mkdir(parents=True)
        if leftover in ("partial", "skills"):
            (own_folder / "note").write_text("unfinished")
        raise PermissionError("cannot finish setup")

    with monkeypatch.context() as patch:
        patch.setattr(plan, "workspace_for", blocked)
        assert runner.execute(run, ask=Responses())["status"] == "failed"
    service.resume(run, lambda policy: "terminal", preflight=enforced)
    assert runner.execute(run, ask=Responses("ok"))["status"] == "done"
    diagnostics = " ".join(runner.report(run)["diagnostics"])
    assert ("cleanup incomplete" in diagnostics) == (leftover in ("partial", "skills"))
