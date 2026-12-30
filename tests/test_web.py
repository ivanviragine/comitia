"""The page's service and server: the same rules as the command line, over HTTP."""

from __future__ import annotations

import json
import subprocess
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from typing import Any
from unittest.mock import Mock

import pytest
from conftest import Project, fake_preflight
from test_claims import CLAIM, REVIEW
from test_runner import Responses, prepare
from typer.testing import CliRunner

from comitia import (
    cli,
    commands,
    contract,
    diffs,
    host,
    recipe,
    runner,
    store,
    web,
)
from comitia import (
    service as execution,
)


@pytest.fixture(autouse=True)
def example(project):
    project.write("recipes/review.yml", REVIEW)


def make(
    project: Project, *, can_approve: bool = True, from_terminal: bool | None = None
) -> web.Service:
    def run_now(folder: store.RunFolder) -> None:
        runner.execute(
            folder, ask=Responses(CLAIM, '{"F1":{"verdict":"open","reason":"same","matches":[1]}}')
        )

    return web.Service(
        project.root,
        can_approve=can_approve,
        from_terminal=from_terminal,
        preflight=fake_preflight,
        spawn=run_now,
        home=project.home,
        env={},
    )


REQUEST = {"recipe": "review", "material": ["PRD.md"]}


def test_finished_report_can_be_read_by_store(project):
    subprocess.run(["git", "init", "-q", str(project.root)], check=True)
    page = make(project)
    plan = page.check(REQUEST)["plan"]
    page.start({**REQUEST, "plan_id": plan["plan_id"]})
    runner = CliRunner()
    linked = runner.invoke(commands.app, ["runs", "--worktrees", "--json"])
    assert linked.exit_code == 0, linked.output
    [row] = json.loads(linked.stdout)["runs"]
    assert set(row) == {"store", "run", "status"}
    args = ["report", str(row["run"]), "--store", row["store"], "--json"]
    report = runner.invoke(commands.app, args)
    assert report.exit_code == 0, report.output
    assert json.loads(report.stdout)["outputs"]["views"]["value"][0]["title"] == "risk"
    assert runner.invoke(commands.app, [*args, "--rebuild"]).exit_code != 0


def test_same_plan_and_report(project):
    page = make(project)
    plan = page.check(REQUEST)["plan"]
    p, _ = execution.check(
        project.root,
        "review",
        contract.parse(REVIEW),
        [project.root / "PRD.md"],
        preflight=fake_preflight,
    )
    assert p.plan_id == plan["plan_id"]
    ref = str(page.start({**REQUEST, "plan_id": p.plan_id})["run"])
    assert page.run(ref)["outputs"]["views"]["value"][0]["title"] == "risk"
    assert page.turn(ref, "claims-reader")["role"] == "reader"
    assert "Gate 1" in str(page.material(ref))


def test_direct_start_with_optional_confirmation(project: Project) -> None:
    page = make(project)
    assert page.start(REQUEST) == {"run": 1}
    project.write(".comitia.yml", "approval: strict\n")
    shown = page.start(REQUEST)["confirmation"]
    assert store.run_ids(project.root) == [1]
    assert page.start({**REQUEST, "plan_id": shown["plan"]["plan_id"]}) == {"run": 2}


def test_only_the_plan_that_was_shown_runs(project: Project) -> None:
    service = make(project)
    plan_id = service.check(REQUEST)["plan"]["plan_id"]
    project.write("PRD.md", "# Spec\n\nRewritten after the plan was shown.\n")
    with pytest.raises(web.ApiError) as changed:
        service.start({**REQUEST, "plan_id": plan_id})
    assert changed.value.status == 409 and "changed" in str(changed.value)
    with pytest.raises(web.ApiError) as never:
        service.start({**REQUEST, "plan_id": "0" * 12})
    assert never.value.status == 409
    assert service.runs()["runs"] == []


def test_a_page_not_started_from_a_terminal_approves_nothing(project: Project) -> None:
    reader = make(project, can_approve=False)
    plan_id = reader.check(REQUEST)["plan"]["plan_id"]
    with pytest.raises(web.ApiError) as refused:
        reader.start({**REQUEST, "plan_id": plan_id})
    assert refused.value.status == 403
    assert reader.runs()["runs"] == []

    run = make(project).start({**REQUEST, "plan_id": plan_id})["run"]
    finding = reader.run(str(run))["report"]["findings"][0]["id"]
    with pytest.raises(web.ApiError) as dismissal:
        reader.dismiss(str(run), finding, {"note": "no"})
    assert dismissal.value.status == 403
    # A note is only a claim, so anyone may leave one.
    assert reader.note(str(run), finding, {"text": "looked at it"})["finding"]["notes"]


def test_dismissing_and_checking_again(project: Project) -> None:
    service = make(project)
    first = service.start({**REQUEST, "plan_id": service.check(REQUEST)["plan"]["plan_id"]})["run"]
    finding = service.run(str(first))["report"]["findings"][0]["id"]
    assert service.dismiss(str(first), finding, {"note": "by design"})["finding"]["dismissal"]

    again = {**REQUEST, "prior": str(first)}
    shown = service.check(again)
    assert shown["plan"]["prior"] == first
    second = service.start({**again, "plan_id": shown["plan"]["plan_id"]})["run"]
    report = service.run(str(second))["report"]
    assert next(f for f in report["findings"] if f["id"] == finding)["status"] == "dismissed"


def test_material_stays_inside_the_project(project: Project) -> None:
    service = make(project)
    with pytest.raises(web.ApiError) as outside:
        service.check({"recipe": "review", "material": ["../userhome/secret.md"]})
    assert outside.value.status == 400
    with pytest.raises(web.ApiError):
        service.files("../..")
    names = [entry["name"] for entry in service.files("")["entries"]]
    assert "PRD.md" in names and "recipes" in names and ".git" not in names


@pytest.mark.parametrize("name", list(recipe.builtins()))
def test_recipes_round_trip(project, name):
    page = make(project)
    current = page.recipe(name)
    assert not current["error"]
    rendered = page.validate({"recipe": current["recipe"]})
    assert contract.parse(current["text"]) == contract.parse(rendered["text"])
    assert page.save_recipe("saved", rendered)
    assert page.recipe("saved")["recipe"] == current["recipe"]


def test_setup_from_the_page(project: Project) -> None:
    service = make(project)
    assert service.project()["host"] == {
        "name": "Claude Code",
        "skill_installed": False,
        "asks_before_runs": False,
        "on_path": True,
        "install": host.INSTALL,
        "install_help": host.INSTALL_HELP,
    }
    # Under `host`, the default, only the skill: Claude Code's own settings decide.
    assert service.setup()["changes"]
    state = service.project()["host"]
    assert state["skill_installed"] and not state["asks_before_runs"]
    project.write(".claude/skills/discuss/SKILL.md", "old version")
    assert not service.project()["host"]["skill_installed"]
    assert service.setup()["changes"]
    assert not service.project()["host"]["skill_installed"]
    assert (project.root / ".claude/skills/discuss/SKILL.md").read_text() == "old version"
    # Under `strict`, the rules that make Claude Code ask before every run.
    project.write(".comitia.yml", "approval: strict\n")
    assert service.setup()["changes"]
    assert service.project()["host"]["asks_before_runs"]


# -- the server ------------------------------------------------------------------


@pytest.fixture
def server(project: Project) -> Iterator[web.UIServer]:
    made = web.serve(make(project), token="secret-token")
    thread = threading.Thread(target=made.serve_forever, daemon=True)
    thread.start()
    yield made
    made.shutdown()
    made.server_close()


def call(
    server: web.UIServer,
    path: str,
    *,
    method: str = "GET",
    body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, Any]:
    request = urllib.request.Request(
        f"http://127.0.0.1:{server.port}{path}",
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"X-Comitia-Token": "secret-token", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            raw, status = response.read(), response.status
    except urllib.error.HTTPError as error:
        raw, status = error.read(), error.code
    try:
        return status, json.loads(raw)
    except ValueError:
        return status, raw.decode()


def test_the_server_answers_only_its_own_page(server: web.UIServer) -> None:
    assert call(server, "/api/project")[0] == 200
    assert call(server, "/api/project", headers={"X-Comitia-Token": "wrong"})[0] == 401
    assert call(server, "/api/project", headers={"Host": "evil.example"})[0] == 403
    assert call(server, "/api/project", headers={"Origin": "http://evil.example"})[0] == 403
    assert call(server, "/api/nothing")[0] == 404

    status, shell = call(server, "/", headers={"X-Comitia-Token": ""})
    assert status == 200 and "<title>comitia</title>" in shell
    assert call(server, "/assets/app.js")[0] == 200
    assert call(server, "/assets/../server.py")[0] == 404


def test_a_review_over_http(server: web.UIServer) -> None:
    status, shown = call(server, "/api/check", method="POST", body=REQUEST)
    assert status == 200
    status, started = call(
        server, "/api/runs", method="POST", body={**REQUEST, "plan_id": shown["plan"]["plan_id"]}
    )
    assert status == 200
    status, run = call(server, f"/api/runs/{started['run']}")
    assert status == 200 and run["status"] == "done" and run["report"]["findings"]
    status, listing = call(server, "/api/files?path=recipes")
    assert status == 200 and listing["entries"][0]["name"] == "review.yml"
    assert call(server, "/api/runs/99")[0] == 404


def test_catalog_prunes_hidden_names_before_filesystem_access(project, monkeypatch):
    import os
    from pathlib import Path

    from comitia import catalog

    hidden = (
        ".skill-trials",
        ".git-rewrite",
        "people/.private",
        "skills/.private",
        ".agents/skills/.private",
        ".claude/skills/.private",
    )
    for name in hidden:
        project.write(f"{name}/instructions.md", "Hidden")
        project.write(f"{name}/nested/instructions.md", "Hidden")
        project.write(f"{name}/SKILL.md", "Hidden")
        project.write(f"{name}/skills/excluded/SKILL.md", "Hidden")
    project.write("solo/instructions.md", "Visible")
    project.write("people/reader/instructions.md", "Visible")
    project.write("people/reader/deep/instructions.md", "Too deep")
    skills = [".agents/skills/a", ".claude/skills/b", "people/skills/c", "skills/d"]
    for name in skills:
        project.write(f"{name}/SKILL.md", "Visible")

    def guard(function):
        def checked(path, *args, **kwargs):
            if not isinstance(path, int):
                candidate = Path(os.fsdecode(path))
                if candidate.is_relative_to(project.root):
                    relative = candidate.relative_to(project.root).as_posix()
                    for name in hidden:
                        assert relative != name and not relative.startswith(name + "/"), relative
            return function(path, *args, **kwargs)

        return checked

    monkeypatch.setattr(os, "stat", guard(os.stat))
    monkeypatch.setattr(os, "scandir", guard(os.scandir))
    assert catalog.personas(project.root) == ["people/reader", "solo"]
    assert catalog.skills(project.root) == skills


def test_inaccessible_personas_and_skills_do_not_hide_readable_siblings(project, monkeypatch):
    from pathlib import Path

    from comitia import catalog

    for name in ("private", "people/private", "people/public"):
        project.write(f"{name}/instructions.md", "Persona")
    for name in ("private", "public"):
        project.write(f"skills/{name}/SKILL.md", "Skill")
    original = Path.is_file

    def check(path):
        if path.parent.name == "private" and path.name in {"instructions.md", "SKILL.md"}:
            raise PermissionError("unreadable directory")
        return original(path)

    monkeypatch.setattr(Path, "is_file", check)
    assert catalog.personas(project.root) == ["people/public"]
    assert catalog.skills(project.root) == ["skills/public"]


def test_startup_and_setup_skip_all_editor_probes(server, monkeypatch):
    from comitia import catalog

    for name in ("tools", "personas", "skills", "mcp"):
        monkeypatch.setattr(catalog, name, Mock(side_effect=AssertionError(name)))
    assert call(server, "/api/workspace", headers={"X-Comitia-Token": "wrong"})[0] == 401
    status, workspace = call(server, "/api/workspace")
    assert status == 200 and workspace["root"] == str(server.service.root)
    status, setup = call(server, "/api/project?tools=skip")
    assert status == 200 and setup["host"]
    assert all(setup[name] == [] for name in ("tools", "personas", "skills", "mcp"))
    assert call(server, "/api/recipes")[1]["recipes"]


def test_blocked_directory_allows_navigation_and_limits_retries(server, project, monkeypatch):
    import os
    from concurrent.futures import ThreadPoolExecutor

    from comitia import catalog

    folder = project.write("blocked/reader/instructions.md", "Visible").parent.parent
    original = os.scandir
    entered = threading.Event()
    release = threading.Event()
    scans = []

    def blocked(path):
        if path == folder:
            scans.append(path)
            entered.set()
            assert release.wait(8)
        return original(path)

    monkeypatch.setattr(catalog, "tools", lambda *args, **kwargs: [])
    monkeypatch.setattr(os, "scandir", blocked)
    with ThreadPoolExecutor(max_workers=1) as pool:
        editor = pool.submit(call, server, "/api/project")
        try:
            assert entered.wait(3)
            for path in ("workspace", "recipes", "runs", "project?tools=skip"):
                assert call(server, "/api/" + path)[0] == 200
            assert call(server, "/api/project")[0] == 503
            assert not editor.done() and scans == [folder]
        finally:
            release.set()
        assert editor.result()[1]["personas"] == ["blocked/reader"]
    assert call(server, "/api/project")[0] == 200


def test_the_form_offers_what_each_tool_takes(project: Project) -> None:
    project.write("personas/skeptic/instructions.md", "Doubt everything.\n")
    project.write("skills/verify/SKILL.md", "Check the figures.")
    project.write(".mcp.json", '{"mcpServers":{"metrics":{}}}')
    described = make(project).project()
    assert described["skills"] == ["skills/verify"]
    assert described["mcp"] == ["metrics"]
    tools = {tool["id"]: tool for tool in described["tools"]}
    # Only tools that can be asked a question take part; the IDEs cannot.
    assert "claude" in tools and "vscode" not in tools
    codex = {model["id"]: model for model in tools["codex"]["models"]}
    assert codex["gpt-6.2-sol"]["family"] == "openai"
    assert tools["claude"]["efforts"]
    claude = tools["claude"]["models"]
    for model_id, tier in (("claude-sonnet-5.6", "balanced"), ("claude-opus-5.6", "powerful")):
        assert [model for model in claude if model["id"] == model_id] == [
            {"id": model_id, "tier": tier, "family": "anthropic"}
        ]
    assert set(tools["antigravity-cli"]["efforts"]) == {"low", "medium", "high", "xhigh"}
    # The newest Gemini models are offered as soon as crossby knows them.
    gemini = {model["id"]: model for model in tools["antigravity-cli"]["models"]}
    assert gemini["gemini-4-neon"]["family"] == "google"
    assert "gemini-4-hydrogen" in gemini and "gemini-helium" in gemini
    assert described["personas"] == ["personas/skeptic"]
    assert described["companies"]["anthropic"] == "Anthropic"


DIFF = (
    "diff --git a/PRD.md b/PRD.md\n--- a/PRD.md\n+++ b/PRD.md\n"
    "@@ -1 +1 @@\n-old\n+Tokens are single-use.\n"
)


def test_a_pull_request_from_the_page(project: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    fetched = {"text": DIFF}

    def capture(command: list[str], root: Any, what: str) -> str:
        if command[:3] == ["gh", "pr", "diff"]:
            return fetched["text"]
        return "abc123" if command[0] == "gh" else "def456"  # the PR's head, then HEAD

    monkeypatch.setattr(diffs, "_capture", capture)
    monkeypatch.setattr(
        diffs, "revision", lambda *args: {"pr": 12, "repo": "github.com/a/b", "head": "a" * 40}
    )
    service = make(project)
    request = {"recipe": "review", "pr": "12"}

    shown = service.check(request)

    [item] = shown["plan"]["material"]
    assert item["path"].endswith("/pr-12.diff") and str(project.root) not in item["path"]
    assert shown["previews"] == {item["path"]: DIFF}
    assert "not at pull request 12's head" in shown["warnings"][0]

    # A pull request that moved since the plan was shown is a different plan.
    fetched["text"] = DIFF + "+more\n"
    with pytest.raises(web.ApiError, match="plan changed"):
        service.start({**request, "plan_id": shown["plan"]["plan_id"]})

    again = service.check(request)
    run = service.run(str(service.start({**request, "plan_id": again["plan"]["plan_id"]})["run"]))
    assert run["status"] == "done"
    assert run["sources"]["pr"]["pr"] == 12  # so "Check again" fetches it anew

    with pytest.raises(web.ApiError, match="Supply a goal or material"):
        service.check({"recipe": "review"})
    with pytest.raises(web.ApiError, match="by its number"):
        service.check({"recipe": "review", "pr": "twelve"})


def test_human_resume(project):
    from test_contract import BASE

    project.write("recipes/review.yml", BASE)
    page = make(project)
    run = str(page.start({**REQUEST, "plan_id": page.check(REQUEST)["plan"]["plan_id"]})["run"])
    pending = page.run(run)["pending"]
    with pytest.raises(web.ApiError):
        make(project, can_approve=False).resume(run, {})
    page.resume(run, {"role": "chair", "request_id": pending["id"], "reply": '{"final":"ship"}'})
    assert page.run(run)["outputs"]["result"]["value"] == "ship"


def test_compare(project):
    page = make(project)
    for prior in (None, 1):
        payload = {**REQUEST, "prior": prior}
        page.start({**payload, "plan_id": page.check(payload)["plan"]["plan_id"]})
    assert page.compare("1", "2")["related"]
    assert page.compare("1", "2")["rows"][0]["id"] == "F1"


# -- the page under the approval presets ---------------------------------------------------


class _Server:
    """What `comitia ui` serves, without serving."""

    def url(self) -> str:
        return "http://127.0.0.1:0/"

    def serve_forever(self) -> None:
        return None

    def server_close(self) -> None:
        return None


def _ui_started_by_an_agent(monkeypatch: pytest.MonkeyPatch) -> list[web.Service]:
    """`comitia ui` with no terminal of the user's; returns the service it would serve."""
    served: list[web.Service] = []
    monkeypatch.setenv("CODEX_THREAD_ID", "test")
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    monkeypatch.setattr(web, "serve", lambda service, port: served.append(service) or _Server())
    result = CliRunner().invoke(commands.app, ["ui", "--no-open"])
    assert result.exit_code == 0, result.output
    return served


def test_under_host_a_page_an_agent_started_can_approve(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    [served] = _ui_started_by_an_agent(monkeypatch)
    assert served.can_approve and not served.from_terminal

    service = make(project, can_approve=True, from_terminal=False)
    shown = service.check(REQUEST)
    run = service.run(str(service.start({**REQUEST, "plan_id": shown["plan"]["plan_id"]})["run"]))
    assert run["approved_via"] == "the page (approval: host)"


def test_under_strict_a_page_an_agent_started_approves_nothing(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    project.write(".comitia.yml", "approval: strict\n")

    [served] = _ui_started_by_an_agent(monkeypatch)

    assert not served.can_approve and not served.from_terminal


def test_a_recipe_that_tightens_to_strict_is_refused_from_a_page_an_agent_started(
    project: Project,
) -> None:
    text = (project.root / "recipes/review.yml").read_text()
    project.write("recipes/review.yml", text + "approval: strict\n")
    service = make(project, can_approve=True, from_terminal=False)
    shown = service.check(REQUEST)
    assert shown["plan"]["approval"] == "strict"
    assert not shown["can_approve"]
    assert service.project()["approval"] == "host"
    assert not service.project()["from_terminal"]

    with pytest.raises(web.ApiError) as refused:
        service.start({**REQUEST, "plan_id": shown["plan"]["plan_id"]})

    assert refused.value.status == 403 and "not started from a terminal" in str(refused.value)
    assert store.run_ids(project.root) == []
    # Started from the user's own terminal, the same plan runs, approved as before.
    terminal = make(project, can_approve=True, from_terminal=True)
    started = terminal.start({**REQUEST, "plan_id": shown["plan"]["plan_id"]})
    assert terminal.run(str(started["run"]))["approved_via"] == "the comitia page"


def test_under_strict_a_page_an_agent_started_cannot_dismiss(project: Project) -> None:
    project.write(".comitia.yml", "approval: strict\n")
    terminal = make(project, can_approve=True, from_terminal=True)
    shown = terminal.check(REQUEST)
    run = str(terminal.start({**REQUEST, "plan_id": shown["plan"]["plan_id"]})["run"])
    agents = make(project, can_approve=True, from_terminal=False)

    with pytest.raises(web.ApiError) as refused:
        agents.dismiss(run, "F1", {"note": "Not now."})

    assert refused.value.status == 403
    assert terminal.dismiss(run, "F1", {"note": "Not now."})["finding"]["status"] == "dismissed"


def test_queued_delphi_reply_is_private(server, project):
    run = prepare(
        project,
        """participants:
  a: {human: true}
  b: {human: true}
exchange: {type: delphi, minimum: 2, max_rounds: 1}
outputs:
  estimate: {type: aggregate, source: exchange}
""",
    )
    assert runner.execute(run)["status"] == "waiting"
    for value in ("168223", "583464"):
        req = runner.report(run)["pending"]
        execution.resume(
            run, lambda policy: "terminal", request_id=req["id"], role=req["role"], reply=value
        )
        # The reply is durable but the background worker has not consumed it yet.
        assert runner.report(run)["pending"] is None
        for suffix in ("", "/resume"):
            status, data = call(server, f"/api/runs/{run.id}{suffix}")
            assert status == 200 and data["pending"] is None
            assert value not in json.dumps(data)
        runner.execute(run)
    assert runner.report(run)["outputs"]["estimate"]["value"]["value"] == 375843.5


def test_anonymous_comparisons_on_either_side(server, project):
    from test_delphi import DELPHI, build

    first = build(project, DELPHI)
    shared = prepare(project, REVIEW)
    last = build(project, DELPHI)
    for run in (first, last):
        assert (
            runner.execute(run, ask=Responses("11", "24", "92", "13", "27", "93"))["status"]
            == "done"
        )
    runner.execute(shared, ask=Responses(CLAIM))

    for left, right in [(first, last), (first, shared), (shared, last)]:
        status, data = call(server, f"/api/compare/{left.id}/{right.id}")
        assert status == 200
        assert "secret" not in json.dumps(data)
        for side in data["runs"]:
            if side["run"] == shared.id:
                assert side["participants"][0]["id"] == "reader"
                assert side["findings"][0]["title"] == "risk"
            else:
                assert side["participants"] == []
                assert side["findings"] == []
                assert {o["type"] for o in side["outputs"]} == {"aggregate", "transcript"}
                assert all(set(o) == {"type", "status"} for o in side["outputs"])


def test_version_preview_required_before_resuming(project):
    run = prepare(project)
    run.update_state(status="stopped")

    def updated(req):
        report = fake_preflight(req)
        return report.model_copy(
            update={
                "provenance": report.provenance.model_copy(update={"installed_version": "1.0.2"})
            }
        )

    page = web.Service(project.root, can_approve=True, preflight=updated, spawn=lambda folder: None)
    ref = str(run.id)
    with pytest.raises(web.ApiError, match="versions changed"):
        page.resume(ref, {})
    changes = page.resumption(ref)["version_changes"]
    assert changes and "1.0.2" in changes[0]
    work = page.resumption(ref)["resume_work"]
    with pytest.raises(web.ApiError, match="Remaining work changed"):
        page.resume(ref, {"version_changes": changes, "resume_work": dict(work, max_sessions=10)})
    page.resume(ref, {"version_changes": changes, "resume_work": work})
    assert run.read_state()["approved_versions"] == {"reader": "1.0.2"}


def test_changed_chair_shortcut_cannot_start_a_different_recipe(project):
    service = make(project)
    payload = {"recipe": "human-council", "goal": "Offline beta", "shortcut": "chair"}
    checked = service.check(payload)
    project.write("recipes/human-council.yml", REVIEW)
    with pytest.raises(web.ApiError, match="source changed") as stale:
        service.start({**payload, "origin": "builtin", "plan_id": checked["plan"]["plan_id"]})
    assert stale.value.status == 409
    with pytest.raises(web.ApiError, match="human panel lead") as changed:
        service.check({**payload, "origin": "project"})
    assert changed.value.status == 409
    assert not service.runs()["runs"]


def test_grok_catalog_has_live_models_and_separate_effort_rules(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    from crossby.ai_tools.grok_build import GrokBuildAdapter
    from crossby.models.ai import AIModel

    monkeypatch.setattr(
        GrokBuildAdapter,
        "get_models",
        lambda self: [AIModel(id="composer-2.5"), AIModel(id="grok-4.7")],
    )
    tools = {tool["id"]: tool for tool in make(project).project()["tools"]}
    assert tools["grok"]["name"] == "Grok Build"
    assert tools["grok"]["effort_requires_model"]
    assert tools["grok"]["models"] == [
        {"id": "composer-2.5", "tier": None, "family": "xai"},
        {"id": "grok-4.7", "tier": None, "family": "xai"},
    ]
    assert tools["cursor"]["name"] == "Cursor"
    assert not tools["cursor"]["effort_requires_model"]


def test_only_bundled_assets_are_served(server, tmp_path, monkeypatch):
    from comitia.web import server as http

    assert set(http._STATIC_ASSETS) == {p.name for p in http.STATIC_ROOT.iterdir() if p.is_file()}
    for name in http._STATIC_ASSETS:
        assert call(server, "/assets/" + name)[0] == 200
    assert call(server, "/assets/./app.js")[0] == 404
    assert call(server, "/assets/app.js.map")[0] == 404
    link = tmp_path / "link.js"
    link.symlink_to(http.STATIC_ROOT / "app.js")
    monkeypatch.setitem(http._STATIC_ASSETS, "app.js", (link, "text/javascript"))
    assert call(server, "/assets/app.js")[0] == 404


def test_unreadable_parent_cannot_approve_through_browser(project, monkeypatch):
    from comitia import host

    monkeypatch.setattr(host, "under_agent", lambda env=None: True)
    served = []
    monkeypatch.setattr(web, "serve", lambda service, port: served.append(service) or _Server())
    result = CliRunner().invoke(commands.app, ["ui", "--no-open"])
    assert result.exit_code == 0, result.output
    assert not served[0].can_approve
    assert not served[0].check(REQUEST)["can_approve"]
    # A recipe can require host approval even on an otherwise unattended page.
    assert not make(project, can_approve=True, from_terminal=False)._can_approve("host")


@pytest.mark.parametrize("path", ["/api/runs/{id}", "/api/runs/{id}/material", "/api/runs"])
def test_http_response_rechecks_audience_after_serialization(server, project, monkeypatch, path):
    from test_binding import DIRECT

    from comitia import control
    from comitia.web import server as http

    run = prepare(project, DIRECT, goal="OWNER_PRIVATE")
    original = http.json.dumps
    current = control.turn_state
    changed = False

    def serialize(value, *args, **kwargs):
        nonlocal changed
        text = original(value, *args, **kwargs)
        if isinstance(value, dict) and ("run" in value or "runs" in value or "files" in value):
            changed = True
        return text

    def audience(folder):
        if changed:
            return "actionable", "next"
        return current(folder)

    monkeypatch.setattr(http.json, "dumps", serialize)
    monkeypatch.setattr(control, "turn_state", audience)
    status, data = call(server, path.format(id=run.id))
    assert changed and status == 409
    assert "OWNER_PRIVATE" not in str(data)


def test_unreadable_installed_skill_does_not_block_project(project, monkeypatch):
    from pathlib import Path

    page = make(project)
    skill = project.write(".claude/skills/discuss/SKILL.md", "old")
    read = Path.read_bytes

    def denied(path):
        if path == skill:
            raise PermissionError
        return read(path)

    monkeypatch.setattr(Path, "read_bytes", denied)
    assert not page.project()["host"]["skill_installed"]


def test_launch_failure_keeps_the_reply_and_allows_immediate_resume(project):
    from test_contract import BASE

    from comitia import control, locking

    project.write("recipes/review.yml", BASE)
    page = make(project)
    run = str(page.start({**REQUEST, "plan_id": page.check(REQUEST)["plan"]["plan_id"]})["run"])
    pending = page.run(run)["pending"]

    def denied(folder):
        raise PermissionError("secret/path/run.log")

    broken = web.Service(project.root, can_approve=True, preflight=fake_preflight, spawn=denied)
    payload = {"role": "chair", "request_id": pending["id"], "reply": '{"final":"ship"}'}
    assert broken.resume(run, payload) == {"run": int(run)}
    data = page.run(run)
    assert data["status"] == "failed" and data["turn_state"] == "queued"
    assert "resume" in data["actions"] and data["reason"] == control.LAUNCH_FAILED
    assert "secret" not in json.dumps(data) and "ship" not in json.dumps(data)
    folder = store.find_run(project.root, run)
    folder.update_state(status="stopped", reason="PRIVATE ERROR")
    assert "PRIVATE ERROR" not in json.dumps(page.run(run))
    folder.update_state(reason=locking.HANDOFF_BLOCKED)
    assert page.run(run)["reason"] == locking.HANDOFF_BLOCKED
    page.resume(run, {})
    assert page.run(run)["outputs"]["result"]["value"] == "ship"


def test_failed_first_launch_shows_existing_run(project):
    def denied(folder):
        raise OSError("no worker")

    page = web.Service(project.root, can_approve=True, preflight=fake_preflight, spawn=denied)
    result = page.start({**REQUEST, "plan_id": page.check(REQUEST)["plan"]["plan_id"]})
    data = page.run(str(result["run"]))
    assert data["status"] == "failed" and "resume" in data["actions"]


def test_progress_refresh_reuses_only_unchanged_capture_checks(project, monkeypatch):
    from pathlib import Path

    from comitia import control

    run = prepare(project, REVIEW, material=[project.root / "PRD.md"])
    page = make(project)
    ref = str(run.id)
    copy = next(run.material.iterdir())
    read = Path.read_bytes
    reads = []
    clock = Mock()
    clock.monotonic.return_value = 60
    monkeypatch.setattr(control, "time", clock)

    def count(path):
        if path == copy:
            reads.append(path)
        return read(path)

    monkeypatch.setattr(Path, "read_bytes", count)
    for _ in range(4):
        page.run(ref, poll=True)
    assert reads == [copy]
    page.run(ref)
    assert len(reads) == 2
    clock.monotonic.return_value += 60
    page.run(ref, poll=True)
    assert len(reads) == 3
    original = run.inputs.read_bytes()
    run.inputs.write_text("{}")
    with pytest.raises(web.ApiError):
        page.run(ref, poll=True)
    run.inputs.write_bytes(original)
    page.run(ref, poll=True)
    copy.write_bytes(b"x" * copy.stat().st_size)
    with pytest.raises(web.ApiError, match="Captured material changed"):
        page.run(ref, poll=True)
