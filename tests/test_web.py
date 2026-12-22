"""The page's service and server: the same rules as the command line, over HTTP."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from typing import Any

import pytest
from conftest import FakeAsk, Project, fake_preflight, simple_review
from typer.testing import CliRunner

from comitia import cli, diffs, engine, host, store, web


def review(phase: str, tool: str, prompt: str) -> Any:
    """The standard first review; on a check-again, reviewers give no verdicts."""
    if phase == "verdicts":
        return {"verdicts": []}
    return simple_review(phase, tool, prompt)


def make(
    project: Project, *, can_approve: bool = True, from_terminal: bool | None = None
) -> web.Service:
    def run_now(folder: store.RunFolder) -> None:
        engine.execute(folder, ask=FakeAsk(review))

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


def test_a_plan_with_a_warning_can_still_be_approved(project: Project) -> None:
    # Cursor with no model: its route is unknown, and the recipe limits no companies.
    project.write(
        "recipes/review.yml",
        "participants:\n  - {id: claude, tool: claude}\n  - {id: cursor, tool: cursor}\n",
    )
    service = make(project)
    shown = service.check(REQUEST)
    assert shown["plan"]["refusals"] == []
    assert shown["plan"]["warnings"][0].startswith("cursor: its route cannot be determined")

    started = service.start({**REQUEST, "plan_id": shown["plan"]["plan_id"]})

    assert service.run(str(started["run"]))["approved_via"] == "the page (approval: host)"


def test_a_review_from_plan_to_report(project: Project) -> None:
    service = make(project)
    shown = service.check(REQUEST)
    assert shown["plan"]["refusals"] == []
    assert shown["names"]["anthropic"] == "Anthropic"

    started = service.start({**REQUEST, "plan_id": shown["plan"]["plan_id"]})
    run = service.run(str(started["run"]))
    assert run["status"] == "done"
    assert run["approved_via"] == "the page (approval: host)"
    assert run["report"]["approval"] == "host"
    assert run["report"]["findings"]
    assert service.runs()["runs"][0]["counts"]["open"] == len(run["report"]["findings"])

    first = run["report"]["findings"][0]
    turn = service.turn(str(first["turns"][0]["run"]), first["turns"][0]["turn"])
    assert turn["text"]
    assert "Gate 1" in service.material(str(started["run"]))["files"][0]["text"]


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


def test_recipes_round_trip_between_form_and_yaml(project: Project) -> None:
    service = make(project)
    listed = {item["name"]: item["source"] for item in service.recipes()["recipes"]}
    assert listed["review"] == "project" and listed["prd-review"] == "starter"

    form = service.recipe("review")["recipe"]
    form["participants"].append({"id": "codex", "tool": "codex", "model": "", "effort": None})
    form["limits"]["turn_timeout"] = "90s"
    form["providers"] = ["anthropic", "google", "openai"]
    service.save_recipe("wider", {"recipe": form, "new": True})
    saved = service.recipe("wider")
    assert saved["source"] == "project"
    assert [p["id"] for p in saved["recipe"]["participants"]] == ["claude", "gemini", "codex"]
    assert saved["recipe"]["limits"]["turn_timeout"] == "90s"
    assert "model: ''" not in saved["text"]

    with pytest.raises(web.ApiError) as taken:
        service.save_recipe("wider", {"recipe": form, "new": True})
    assert taken.value.status == 409
    with pytest.raises(web.ApiError) as invalid:
        service.save_recipe("broken", {"text": "format: panel\nparticipants: []\n"})
    assert invalid.value.status == 400
    assert not (project.root / "recipes" / "broken.yml").exists()

    service.delete_recipe("wider")
    assert "wider" not in {item["name"] for item in service.recipes()["recipes"]}


def test_setup_from_the_page(project: Project) -> None:
    service = make(project)
    assert service.project()["host"] == {
        "name": "Claude Code",
        "skill_installed": False,
        "asks_before_runs": False,
        "on_path": True,
        "install": host.INSTALL,
    }
    # Under `host`, the default, only the skill: Claude Code's own settings decide.
    assert service.setup()["changes"]
    state = service.project()["host"]
    assert state["skill_installed"] and not state["asks_before_runs"]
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
    assert call(server, "/assets/styles.css")[0] == 200
    assert call(server, "/assets/unlisted.css")[0] == 404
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


def test_the_form_offers_what_each_tool_takes(project: Project) -> None:
    project.write("personas/skeptic/instructions.md", "Doubt everything.\n")
    described = make(project).project()
    tools = {tool["id"]: tool for tool in described["tools"]}
    # Only tools that can be asked a question take part; the IDEs cannot.
    assert "claude" in tools and "vscode" not in tools
    assert tools["claude"]["efforts"]
    claude = {model["id"] for model in tools["claude"]["models"]}
    assert {"claude-sonnet-5.6", "claude-opus-5.6"} <= claude
    opencode = {model["id"] for model in tools["opencode"]["models"]}
    assert {"anthropic/claude-sonnet-5-6", "anthropic/claude-opus-5-6"} <= opencode
    assert set(tools["antigravity-cli"]["efforts"]) == {"low", "medium", "high", "xhigh"}
    # The newest Gemini models are offered as soon as crossby knows them.
    gemini = {model["id"]: model for model in tools["antigravity-cli"]["models"]}
    assert gemini["gemini-4-neon"]["family"] == "google"
    assert "gemini-4-hydrogen" in gemini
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
    service = make(project)
    request = {"recipe": "review", "pr": "12"}

    shown = service.check(request)

    [item] = shown["plan"]["material"]
    assert item["path"].endswith("/diffs/pr-12.diff") and str(project.root) not in item["path"]
    assert shown["previews"] == {item["path"]: DIFF}
    assert "not at pull request 12's head" in shown["warnings"][0]

    # A pull request that moved since the plan was shown is a different plan.
    fetched["text"] = DIFF + "+more\n"
    with pytest.raises(web.ApiError, match="plan changed"):
        service.start({**request, "plan_id": shown["plan"]["plan_id"]})

    again = service.check(request)
    run = service.run(str(service.start({**request, "plan_id": again["plan"]["plan_id"]})["run"]))
    assert run["status"] == "done"
    assert list(run["sources"].values()) == [{"pr": 12}]  # so "Check again" fetches it anew

    with pytest.raises(web.ApiError, match="files, a pull request or a Git range"):
        service.check({"recipe": "review"})
    with pytest.raises(web.ApiError, match="by its number"):
        service.check({"recipe": "review", "pr": "twelve"})


def test_the_page_resumes_a_stopped_run_on_the_users_approval(project: Project) -> None:
    from test_resume import _stopped_after_claude

    folder, _ask = _stopped_after_claude(project)

    def run_now(run: store.RunFolder) -> None:
        engine.execute(run, ask=FakeAsk(review), resume=bool(run.read_state().get("resuming")))

    def service(can_approve: bool) -> web.Service:
        return web.Service(
            project.root,
            can_approve=can_approve,
            preflight=fake_preflight,
            spawn=run_now,
            home=project.home,
            env={},
        )

    left = service(True).resumption(str(folder.id))
    assert left["kept"] == ["claude's first view"] and left["refusals"] == []
    with pytest.raises(web.service.ApiError) as refused:
        service(False).resume(str(folder.id))
    assert refused.value.status == 403
    assert folder.read_state()["status"] == "stopped"

    assert service(True).resume(str(folder.id)) == {"run": folder.id}
    state = folder.read_state()
    assert state["status"] == "done"
    assert state["resumes"][-1]["approved_via"] == "the page (approval: host)"
    with pytest.raises(web.service.ApiError, match="ended with its report"):
        service(True).resumption(str(folder.id))


def test_two_runs_compare_finding_by_finding_only_along_a_line(project: Project) -> None:
    service = make(project)

    def start(prior: str | None = None) -> int:
        request = {**REQUEST, **({"prior": prior} if prior else {})}
        shown = service.check(request)
        return int(service.start({**request, "plan_id": shown["plan"]["plan_id"]})["run"])

    first = start()
    project.write("PRD.md", "# Spec\n\nGate 1 ships when ready. The owner is Ana.\n")
    second = start(prior=str(first))
    third = start()

    along = service.compare(str(second), str(first))
    assert along["related"] is True
    assert [side["run"] for side in along["runs"]] == [first, second]
    rows = {row["id"]: (row["first"], row["second"]) for row in along["rows"]}
    # Every finding of the first run has a status in the check that followed it.
    first_ids = {item["id"] for item in along["runs"][0]["findings"]}
    assert first_ids and all(rows[finding][0] == "new" for finding in first_ids)
    assert all(rows[finding][1] != "absent" for finding in first_ids)

    apart = service.compare(str(first), str(third))
    assert apart["related"] is False and apart["rows"] == []
    assert apart["runs"][1]["findings"]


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
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    monkeypatch.setattr(web, "serve", lambda service, port: served.append(service) or _Server())
    result = CliRunner().invoke(cli.app, ["ui", "--no-open"])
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
