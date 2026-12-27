"""Run the recipes in the guide with scripted replies and real validation."""

from pathlib import Path

import pytest
from test_delphi import enforced
from test_runner import Responses

from comitia import api, runner

ROOT = Path(__file__).resolve().parents[1]


def example(project, path, *, goal=None, material=None, source=None):
    if path.endswith(".md"):
        yaml = (ROOT / path).read_text().split("```yaml\n")[1].split("```")[0]
        recipe = api.parse(yaml)
    else:
        recipe = api.load(ROOT, f"docs/examples/{path}.yml")
    p, inputs = api.check(
        project.root,
        "sample",
        recipe,
        [material] if material else [],
        goal=goal,
        source=source,
        preflight=enforced,
    )
    assert not p.refusals
    shown = api.present(p, inputs, lambda text: None)
    return api.start(p, inputs, shown, lambda policy: "fixture")


@pytest.mark.parametrize(
    ("path", "answers"),
    [
        ("README.md", ["risk", '{"advice":"try","next":"verify"}']),
        (
            "docs/recipes.md",
            [
                '{"to":["delivery"],"question":"risk?"}',
                "timing",
                '{"final":"wait"}',
                '{"recommendation":"wait","minutes":"timing","next_steps":"review"}',
            ],
        ),
    ],
)
def test_authored_examples(project, path, answers):
    run = example(project, path, goal="roll out?")
    assert runner.execute(run, ask=Responses(*answers))["status"] == "done"
    assert all(o["status"] == "available" for o in api.report(run)["outputs"].values())


def test_discussion_and_summary(project):
    run = example(project, "discussion", goal="roll out?")
    assert runner.execute(run, ask=Responses("risk", "cost", "limit", "pilot"))["status"] == "done"
    child = example(project, "summary", source=run.id)
    script = Responses('{"minutes":"pilot"}')
    assert runner.execute(child, ask=script)["status"] == "done"
    assert len(script.prompts) == 1 and "pilot" in script.prompts[0]


def test_revision(project):
    path = project.write("README.md", "First")
    run = example(project, "critique", material=path)
    replies = Responses("clarify", '{"base":"v0","text":"Final","reason":"clear","stop":true}')
    assert runner.execute(run, ask=replies)["status"] == "done"
    assert api.report(run)["outputs"]["draft"]["value"] == "Final"
    assert path.read_text() == "First"


def test_anonymous_estimates(project):
    run = example(project, "delphi", goal="days?")
    for answer in ("10", "12", "17", "10", "11", "13"):
        assert runner.execute(run, ask=Responses())["status"] == "waiting"
        request = api.report(run)["pending"]
        api.resume(
            run,
            lambda policy: "fixture",
            request_id=request["id"],
            role=request["role"],
            reply=answer,
        )
    assert runner.execute(run, ask=Responses())["status"] == "done"
    outputs = api.report(run)["outputs"]
    assert outputs["days"]["value"]["value"] == 11
    assert len(outputs["rounds"]["value"]) == 2


def test_installed_skill_example(project):
    from comitia import host, recipe

    skill = host.skill_text()
    for builtin in recipe.builtins():
        assert f"`{builtin}`" in skill
    for command in host.ASKED:
        assert f"comitia {command}" in skill
    assert "import-journal" not in host.HOOK_REASON
    run = example(project, "src/comitia/skill/SKILL.md", goal="roll out?")
    replies = Responses("risk", "cost", "limit", "pilot", '{"minutes":"pilot"}')
    assert runner.execute(run, ask=replies)["status"] == "done"
    assert api.report(run)["outputs"]["minutes"]["value"] == "pilot"


def test_local_documentation_links():
    import re

    pages = [
        ROOT / "README.md",
        *sorted((ROOT / "docs").rglob("*.md")),
        ROOT / "src/comitia/skill/SKILL.md",
    ]
    for page in pages:
        for target in re.findall(r"\]\(([^)]+)\)", page.read_text()):
            if "://" not in target:
                path = (page.parent / target.split("#")[0]).resolve()
                assert path.is_relative_to(ROOT) and path.exists(), (page.name, target)


def test_release_version():
    import tomllib

    import comitia

    data = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert comitia.__version__ == data["project"]["version"]
