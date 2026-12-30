"""CLI startup, worker liveness and the browser editor on native Windows and POSIX."""

import os
import subprocess
import sys

import pytest
from test_binding import DIRECT

from comitia import __version__, control
from comitia.web import drafts


def test_startup_without_posix_locks():
    check = subprocess.run(
        [
            sys.executable,
            "-c",
            'import sys; sys.modules["fcntl"]=None; from comitia.commands import main; main()',
            "--version",
        ],
        capture_output=True,
        text=True,
    )
    assert check.returncode == 0, check.stderr
    assert check.stdout.strip() == f"comitia {__version__}"


def test_worker_liveness_does_not_signal_the_process():
    assert control.alive(os.getpid())
    assert not control.alive(0)
    assert not control.alive(-1)


@pytest.mark.skipif(sys.platform != "win32", reason="Requires native console signals")
def test_background_worker_survives_console_interrupt(tmp_path):
    from pathlib import Path

    # The probe allocates its own console, separate from the test runner.
    subprocess.run(
        [sys.executable, str(Path(__file__).with_name("windows_console_probe.py"))],
        cwd=tmp_path,
        creationflags=subprocess.CREATE_NO_WINDOW,
        check=True,
        timeout=45,
    )


def test_browser_create_edit_and_delete(project):
    target = drafts.edit(project.root, "saved", {"new": True}, DIRECT)
    assert target == drafts.project_files(project.root)["saved"]
    assert drafts.read(target) == DIRECT
    edited = "# user\n" + DIRECT
    drafts.edit(
        project.root, "saved", {"expected_revision": drafts.revision(DIRECT, target.name)}, edited
    )
    assert drafts.read(target) == edited
    drafts.edit(
        project.root, "saved", {"expected_revision": drafts.revision(edited, target.name)}, None
    )
    assert not target.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Requires native Windows API")
@pytest.mark.parametrize("winerror", [1177, 50])
def test_partial_windows_replacement_restores_original(tmp_path, monkeypatch, winerror):
    import ctypes
    from types import SimpleNamespace

    from comitia import recipe

    target = tmp_path / "original.yml"
    target.write_bytes(b"original")
    (tmp_path / "new").write_bytes(b"replacement")

    def partial(original, replacement, backup, *_):
        os.rename(original, backup)
        ctypes.set_last_error(winerror)
        return 0

    monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **kw: SimpleNamespace(ReplaceFileW=partial))
    with pytest.raises(recipe.RecipeError if winerror == 50 else OSError):
        drafts._Directory(tmp_path, None).swap("new", target.name)
    assert target.read_bytes() == b"original"


@pytest.mark.skipif(sys.platform != "win32", reason="Requires case-insensitive Windows paths")
@pytest.mark.parametrize("filename", ["sample.YML", "SAMPLE.yml"])
def test_repeat_windows_project_recipe_mixed_case(project, filename):
    from test_runner import Responses, prepare

    from comitia import runner, web

    project.write("recipes/" + filename, DIRECT)
    run = prepare(project)
    assert runner.execute(run, ask=Responses("ok"))["status"] == "done"
    page = web.Service(project.root, can_approve=False)
    assert page.run(str(run.id))["repeat"]["recipe"] == filename.split(".")[0]


@pytest.mark.skipif(sys.platform != "win32", reason="Requires case-insensitive Windows paths")
def test_windows_cli_prior_finds_review_started_in_browser(project):
    from conftest import fake_preflight
    from test_claims import CLAIM, REVIEW
    from test_runner import Responses

    from comitia import engine, runner, service, web

    project.write("recipes/Sample.YML", REVIEW)
    page = web.Service(project.root, can_approve=False, preflight=fake_preflight)
    review, inputs = page._build({"recipe": "Sample", "material": ["PRD.md"]})
    assert review.recipe_file == "Sample.YML"
    run = engine.prepare(project.root, review, inputs)
    assert runner.execute(run, ask=Responses(CLAIM))["status"] == "done"
    renewed, _ = service.check(
        project.root,
        "sample",
        service.load(project.root, "sample"),
        [project.root / "PRD.md"],
        prior="last",
        preflight=fake_preflight,
    )
    assert renewed.prior == run.id


def test_replace_retries_only_transient_windows_sharing_errors(tmp_path, monkeypatch):
    from comitia import store

    path = tmp_path / "records.json"
    store.write_json(path, {"old": True})
    replace = os.replace
    blocked = []

    def sharing(source, target):
        if not blocked:
            blocked.append(source)
            error = PermissionError("sharing violation")
            error.winerror = 32
            raise error
        assert source == blocked[0] and store.read_json(target) == {"old": True}
        replace(source, target)

    monkeypatch.setattr(os, "replace", sharing)
    store.write_json(path, {"new": True})
    assert blocked and store.read_json(path) == {"new": True}


@pytest.mark.parametrize("retry", [False, True])
def test_failed_start_cannot_become_an_uncertain_attempt(project, monkeypatch, retry):
    from test_runner import prepare

    from comitia import records, store

    run = prepare(project)
    work = records.Ledger(run)
    if retry:
        work.begin("a", "reader", "response", 2)
        work.finish("a", error="invalid")
    before = records.Ledger(run).data
    with monkeypatch.context() as patch:

        def failed(*args):
            raise PermissionError("persistent failure")

        patch.setattr(store.os, "replace", failed)
        with pytest.raises(PermissionError):
            work.begin("a", "reader", "response", 2)
    work.save()
    assert records.Ledger(run).data == before
    assert not list(run.path.glob("*.tmp"))


def test_windows_writer_waits_beyond_crt_limit_and_lease_fails_fast(tmp_path, monkeypatch):
    import errno
    from types import SimpleNamespace

    from comitia import locking, store

    calls = []

    def busy(fd, mode, size):
        calls.append(mode)
        if len(calls) <= 12:
            raise OSError(errno.EACCES, "contended")

    patch = SimpleNamespace(LK_NBLCK=2, locking=busy)
    monkeypatch.setattr(locking, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setitem(sys.modules, "msvcrt", patch)
    monkeypatch.setattr(locking, "time", SimpleNamespace(sleep=lambda _: None))
    path = tmp_path / "lock"
    with (
        pytest.raises(store.StoreError, match="already owned"),
        locking.exclusive(path, wait=False),
    ):
        pytest.fail("lock unexpectedly acquired")
    assert calls == [2]
    with locking.exclusive(path):
        assert calls == [2] * 13


def test_owned_workspace_cleanup_cannot_discard_a_reply(project, monkeypatch):
    from test_delphi import build
    from test_runner import Responses
    from test_synthesis import BUNDLE

    from comitia import records, runner

    run = build(project, BUNDLE.replace("human: true", "tool: claude"))
    script = Responses("first", '{"choice":"Go","steps":"Check","minutes":"Agreed"}')

    def blocked(workspace):
        raise PermissionError("file is still open")

    monkeypatch.setattr(runner.api, "cleanup", blocked)
    assert runner.execute(run, ask=script)["status"] == "done"
    ledger = records.Ledger(run)
    assert ledger.data["calls"]["synthesis"]["value"]["minutes"] == "Agreed"
    assert not ledger.uncertain(records.verify_plan(run))
    [message] = runner.report(run)["diagnostics"]
    assert "cleanup incomplete" in message and "file is still open" not in message


@pytest.mark.skipif(sys.platform != "win32", reason="Requires Windows sharing semantics")
def test_windows_sharing_denial_releases_before_dispatch(project, monkeypatch):
    import ctypes
    from ctypes import wintypes
    from types import SimpleNamespace

    from test_runner import Responses, prepare

    from comitia import records, runner, store

    run = prepare(project)
    ledger = records.Ledger(run)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.restype = wintypes.HANDLE
    # Allow reads and writes but deny delete sharing until the first retry.
    handle = kernel.CreateFileW(str(ledger.path), wintypes.DWORD(0x80000000), 3, None, 3, 0, None)
    assert handle != wintypes.HANDLE(-1).value
    released = []

    def release(delay):
        if not released:
            assert kernel.CloseHandle(wintypes.HANDLE(handle))
            released.append(delay)

    monkeypatch.setattr(store, "time", SimpleNamespace(sleep=release))
    replies = Responses("ok")
    try:
        assert runner.execute(run, ask=replies)["status"] == "done"
        assert released and len(replies.prompts) == 1
        assert not records.Ledger(run).uncertain(records.verify_plan(run))
    finally:
        release(0)


def test_failed_flush_after_replace_retracts_undispatched_record(project, monkeypatch):
    from test_runner import prepare

    from comitia import records

    run = prepare(project)
    ledger = records.Ledger(run)

    def fail(fd):
        raise OSError("cannot flush")

    monkeypatch.setattr(os, "fsync", fail)
    with pytest.raises(OSError, match="cannot flush"):
        ledger.begin("a", "reader", "response", 2)
    assert not ledger.data["calls"] and not records.Ledger(run).data["calls"]


def test_stop_releases_worker_while_a_reader_blocks_handoff(project):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from test_runner import Responses, prepare

    from comitia import locking, records, runner

    run = prepare(project, DIRECT.replace("tool: claude", "human: true"))
    waiting = threading.Event()

    class ObservedStop(threading.Event):
        def wait(self, timeout=None):
            waiting.set()
            return super().wait(timeout)

    cancel = ObservedStop()
    with ThreadPoolExecutor(max_workers=1) as pool, locking.publication(run.path / ".handoff"):
        future = pool.submit(runner.execute, run, ask=Responses(), cancel=cancel)
        assert waiting.wait(5)
        cancel.set()
        assert future.result(timeout=5)["status"] == "stopped"
        with records.lease(run):
            assert records.Ledger(run).data["pending"] is None
    run.update_state(status="starting")
    assert runner.execute(run, ask=Responses())["status"] == "waiting"


def test_windows_version_argument_is_one_shell_word(monkeypatch, tmp_path):
    import re
    import shlex

    from comitia import commands

    changes = ["reader (claude) changed from 1.0.0 to 1.0.2", "other changed from %v% to 1.2+ü!"]
    with monkeypatch.context() as m:
        m.setattr(commands.sys, "platform", "win32")
        value = commands._version_confirmation(2, "a10", changes)
    assert re.fullmatch("[a-zA-Z0-9_.+-]+", value)
    assert "1.2+" in value
    assert all(word in value for word in ("reader", "claude", "1.0.0", "1.0.2"))
    assert shlex.quote(value) == value
    if sys.platform == "win32":
        script = tmp_path / "echo_args.py"
        script.write_text("import sys\nprint(repr(sys.argv[1:]))\n")
        result = subprocess.run(
            f'"{sys.executable}" echo_args.py --confirm-versions {value}',
            cwd=tmp_path,
            shell=True,
            capture_output=True,
            text=True,
            check=True,
        )
        assert result.stdout.strip() == repr(["--confirm-versions", value])


@pytest.mark.parametrize("shell", ["cmd", "pwsh"] if sys.platform == "win32" else ["split"])
def test_windows_check_command_round_trip(project, monkeypatch, shell):
    import json
    import re

    from typer.testing import CliRunner

    from comitia import commands, records, store

    if shell == "pwsh":
        import shutil

        if not shutil.which("pwsh"):
            pytest.skip("PowerShell 7 unavailable")
    project.write(".comitia.yml", "approval: none\n")
    project.write(
        "recipes/check_example.yml",
        DIRECT.replace("tool: claude", "human: true") + "parameters: {days: integer}\n",
    )
    path = project.write("two words & 100%.md", "content")
    goal = 'Ask "why" & echo %PATH% !bang! $HOME | <input> _41 café'
    args = [
        "check",
        "check_example",
        "--material",
        str(path),
        "--goal",
        goal,
        "--params",
        '{"days": 5}',
        "--origin",
        "first_run",
        "--launch-key",
        "a" * 32,
        "--json",
    ]
    with monkeypatch.context() as patch:
        patch.setattr(sys, "platform", "win32")
        result = CliRunner().invoke(commands.app, args)
    assert result.exit_code == 0, result.output
    checked = json.loads(result.stdout)
    cmd = checked["run_command"]
    assert re.fullmatch(r"comitia run [\w.+ -]+", cmd) and "days" in cmd
    if shell != "split":
        launch = ["cmd", "/d", "/c"] if shell == "cmd" else ["pwsh", "-NoProfile", "-Command"]
        result = subprocess.run(
            [*launch, cmd + " --json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        assert result.returncode == 0, result.stderr + result.stdout
        data = json.loads(result.stdout)
        assert data["status"] == "waiting"
        run = store.find_run(project.root, data["run"])
    else:
        runs = []
        monkeypatch.setattr(commands, "launch", lambda run, *_: runs.append(run))
        replayed = CliRunner().invoke(commands.app, cmd.split()[1:])
        assert replayed.exit_code == 0, replayed.output
        run = runs[0]
    actual = records.verify_plan(run)
    assert actual.plan_id == checked["plan_id"] and actual.goal == goal


def test_windows_command_limits_apply_after_escaping(project, monkeypatch):
    import json

    from typer.testing import CliRunner

    from comitia import commands

    project.write("recipes/short.yml", DIRECT.replace("tool: claude", "human: true"))
    monkeypatch.setattr(sys, "platform", "win32")
    args = ["check", "short", "--json", "--goal"]
    result = CliRunner().invoke(commands.app, [*args, "?" * 2800])
    assert result.exit_code == 0, (result.exception, result.stderr[:120])
    data = json.loads(result.stdout)
    assert len(data["run_command"]) > 8191 and "PowerShell" in data["command_warning"]
    result = CliRunner().invoke(commands.app, [*args, "é" * 6000])
    assert result.exit_code == 0 and len(json.loads(result.stdout)["run_command"]) < 8191
    result = CliRunner().invoke(commands.app, [*args, "!" * 11000])
    assert result.exit_code == 2
    data = json.loads(result.stdout)
    assert data["plan_id"] and "too long" in data["refusals"][0] and "run_command" not in data


def test_linked_folder_keeps_builtins_separate_from_overrides(project):
    from conftest import fake_preflight

    from comitia import recipe, web

    page = web.Service(project.root, can_approve=False, preflight=fake_preflight)
    name = "second-opinion"
    original = page.recipe(name)
    project.write(f"recipes/{name}.yml", DIRECT)
    override = page.recipe(name)
    assert override["source"] == "project"
    elsewhere = project.link_recipes()
    catalog = page.recipes()
    assert "linked" in catalog["warning"]
    assert {r["name"] for r in catalog["recipes"]} == set(recipe.builtins())
    assert page.recipe(name) == original
    payload = {"recipe": name, "goal": "test", "origin": "builtin"}
    checked = page.check(payload)["plan"]
    assert not checked.get("recipe_file") and not checked["refusals"]
    with pytest.raises(web.ApiError, match="source changed"):
        page.check(dict(payload, origin="project"))
    with pytest.raises(web.ApiError, match="removed"):
        page.check(dict(payload, expected_revision=override["revision"]))
    with pytest.raises(web.ApiError, match="linked"):
        page.recipe("review")
    with pytest.raises(web.ApiError):
        page.save_recipe("new", {"new": True, "text": DIRECT})
    with pytest.raises(web.ApiError):
        page.delete_recipe(name, {"expected_revision": override["revision"]})
    assert not (elsewhere / "new.yml").exists()
    assert (elsewhere / f"{name}.yml").read_text() == DIRECT


def test_explicit_uppercase_recipe_extension_keeps_catalog_identity(project):
    from pathlib import Path

    from comitia import recipe

    path = project.write("recipes/Sample.YML", DIRECT)
    assert recipe.catalog_identity(project.root, str(path)) == ("Sample", "Sample.YML")
    if sys.platform == "win32":
        assert Path(recipe.catalog_identity(project.root, "Sample")[1]) == Path("Sample.YML")


def test_blocked_reader_times_out_without_losing_a_completed_turn(project, monkeypatch):
    from test_runner import Responses, prepare
    from test_synthesis import BUNDLE

    from comitia import locking, records, runner, service

    run = prepare(project, BUNDLE)
    monkeypatch.setattr(locking, "HANDOFF_TIMEOUT_SECONDS", 0.1)
    with locking.publication(run.path / ".handoff"):
        state = runner.execute(run, ask=Responses("paid answer"))
        assert state["status"] == "stopped" and "reader" in state["reason"]
        assert records.Ledger(run).data["pending"] is None
    service.resume(run, lambda _: "terminal")
    assert runner.execute(run, ask=Responses())["status"] == "waiting"
    assert "paid answer" in runner.report(run)["pending"]["prompt"]


def test_reader_timeout_explains_why_a_queued_reply_is_stopped(project, monkeypatch):
    from test_runner import Responses, prepare
    from test_synthesis import BUNDLE, reply

    from comitia import locking, runner

    run = prepare(project, BUNDLE)
    assert runner.execute(run, ask=Responses("private answer"))["status"] == "waiting"
    reply(run, {"choice": "private decision", "minutes": "new", "steps": "done"})
    monkeypatch.setattr(locking, "HANDOFF_TIMEOUT_SECONDS", 0.1)
    with locking.publication(run.path / ".handoff"):
        assert runner.execute(run, ask=Responses())["status"] == "stopped"
    data = runner.report(run)
    assert data["reason"] == locking.HANDOFF_BLOCKED
    assert "private decision" not in str(data)
    assert "private answer" not in str(data)
