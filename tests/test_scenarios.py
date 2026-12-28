"""Check the published API, commands, browser and bundled files together."""

import json
from importlib.resources import files

import pytest
from test_delphi import enforced
from typer.testing import CliRunner

from comitia import api, commands, recipe, web


@pytest.mark.parametrize("name", list(recipe.builtins()))
def test_same_builtin_in_every_editor(project, name):
    for who in ("buyer", "skeptic"):
        project.write(f"personas/{who}/instructions.md", who)
    page = web.Service(project.root, can_approve=True, preflight=enforced)
    ui = page.check({"recipe": name, "material": ["PRD.md"]})
    spec = api.load(project.root, name)
    p, _ = api.check(project.root, name, spec, [project.root / "PRD.md"], preflight=enforced)
    assert ui["plan"]["plan_id"] == p.plan_id
    assert api.Recipe.model_validate(page.recipe(name)["recipe"]) == spec


def test_assets():
    root = files("comitia")
    for path in (
        "skill/SKILL.md",
        "web/static/app.js",
        "web/static/styles.css",
        "web/static/index.html",
    ):
        assert root.joinpath(path).read_bytes()
    assert not root.joinpath("discussion/panel.py").is_file()


def test_cli_recovery_and_result(project):
    project.write(".comitia.yml", "approval: none")
    project.write(
        "recipes/request.yml",
        recipe.builtins()["second-opinion"].replace("tool: claude", "human: true"),
    )

    def call(*args):
        result = CliRunner().invoke(commands.app, [*args, "--json"])
        assert result.exit_code == 0, result.output
        return json.loads(result.output)

    checked = call("check", "request", "--goal", "test")
    data = call("run", "request", "--goal", "test", "--plan", checked["plan_id"])
    request = data["pending"]
    call(
        "resume",
        "1",
        "--role",
        request["role"],
        "--request-id",
        request["id"],
        "--reply",
        "example",
    )
    assert call("report", "1")["outputs"]["opinion"]["value"][0]["value"] == "example"
    assert call("status", "1")["status"] == "done"


def test_goal_only_labels_are_shared_and_bounded(project):
    from test_runner import Responses, prepare

    from comitia import control, runner

    goal = "Check\n rollout " + "x" * 100
    r = prepare(project, goal=goal)
    runner.execute(r, ask=Responses("ok"))
    runs = CliRunner().invoke(commands.app, ["runs"])
    row = web.Service(project.root, can_approve=False).runs()["runs"][0]
    assert runs.exit_code == 0 and row["label"] in runs.output
    assert row["goal"] == goal and len(row["label"]) == 72
    assert row["label"].startswith("Check rollout ") and row["label"].endswith("…")
    assert control.run_label(4, [], None) == "Run 4"
    assert control.run_label(4, ["brief.md"], goal) == "brief.md"


def _installed_version(monkeypatch, version):
    from conftest import fake_preflight

    from comitia import service

    def updated(req):
        report = fake_preflight(req)
        provenance = report.provenance.model_copy(update={"installed_version": version})
        return report.model_copy(update={"provenance": provenance})

    monkeypatch.setattr(service.api, "preflight", updated)


@pytest.mark.parametrize("policy", ["host", "strict"])
def test_hosted_resume_binds_approval_to_version_changes(project, monkeypatch, policy):
    import shlex

    from test_runner import prepare

    from comitia import host

    project.write(".comitia.yml", f"approval: {policy}")
    first, second = prepare(project), prepare(project)
    for folder in [first, second]:
        folder.update_state(status="stopped")
    _installed_version(monkeypatch, "1.0.2")

    launches = []
    monkeypatch.setattr(host, "under_agent", lambda *args: True)
    monkeypatch.setattr(host, "agent_name", lambda: "test agent")
    monkeypatch.setattr(host, "refusal", lambda *args, **kwargs: None)
    monkeypatch.setattr(host, "approved_via", lambda: "strict ask rule")
    monkeypatch.setattr(commands, "launch", lambda folder, *args: launches.append(folder.id))

    def invoke(folder, *args):
        return CliRunner().invoke(commands.app, ["resume", str(folder.id), "--json", *args])

    result = invoke(first)
    assert result.exit_code == 3
    message = json.loads(result.stdout)["error"]
    assert "1.0.0 to 1.0.2" in message
    confirmation = shlex.split(message.split("\n")[-1])
    assert len(confirmation) == 2 and confirmation[0] == "--confirm-versions"
    assert "reader (claude) changed from 1.0.0 to 1.0.2" in message
    assert all(item in confirmation[1] for item in ("reader", "claude", "1.0.0", "1.0.2"))
    hidden = confirmation[1].split("reader")[0]
    assert invoke(first, "--confirm-versions", hidden).exit_code == 3
    altered = confirmation[1].replace("1.0.2", "1.0.4")
    assert invoke(first, "--confirm-versions", altered).exit_code == 3
    assert invoke(second, *confirmation).exit_code == 3
    _installed_version(monkeypatch, "1.0.3")
    assert invoke(first, *confirmation).exit_code == 3
    _installed_version(monkeypatch, "1.0.0")
    assert invoke(first, *confirmation).exit_code == 3
    assert not launches
    for folder in (first, second):
        assert folder.read_state()["status"] == "stopped"
        assert "approved_versions" not in folder.read_state()
    _installed_version(monkeypatch, "1.0.2")
    assert invoke(first, *confirmation).exit_code == 0
    assert launches == [first.id]
    assert first.read_state()["approved_versions"] == {"reader": "1.0.2"}


@pytest.mark.parametrize("policy", ["host", "strict"])
def test_unattended_resume_requires_an_approver_before_offering_confirmation(
    project, monkeypatch, policy
):
    from test_runner import prepare

    from comitia import host

    project.write(".comitia.yml", f"approval: {policy}")
    folder = prepare(project)
    folder.update_state(status="stopped")

    _installed_version(monkeypatch, "1.0.2")
    monkeypatch.setattr(host, "refusal", lambda *args, **kwargs: "No eligible host")
    result = CliRunner().invoke(commands.app, ["resume", str(folder.id), "--json"])
    assert result.exit_code == 3
    error = json.loads(result.stdout)["error"]
    assert ("Nobody here can approve" if policy == "host" else "No eligible host") in error
    assert "--confirm-versions" not in error
    assert folder.read_state()["status"] == "stopped"


@pytest.mark.parametrize("policy", ["strict", "none"])
def test_terminal_version_changes_shown_before_approval(project, monkeypatch, policy):
    from test_runner import prepare

    from comitia import cli

    project.write(".comitia.yml", f"approval: {policy}")
    folder = prepare(project)
    folder.update_state(status="stopped")

    _installed_version(monkeypatch, "1.0.2")
    monkeypatch.setattr(cli, "_interactive", lambda: policy != "none")
    monkeypatch.setattr(cli, "_confirm", lambda question: print(question) or True)
    monkeypatch.setattr(commands, "launch", lambda *args: None)
    result = CliRunner().invoke(commands.app, ["resume", str(folder.id)])
    assert result.exit_code == 0, result.output
    assert "1.0.0 to 1.0.2" in result.output
    if policy == "strict":
        assert result.output.index("1.0.2") < result.output.index("Approve resume?")
    else:
        assert "Approve resume?" not in result.output
