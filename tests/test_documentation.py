"""Run the recipes in the guide with scripted replies and real validation."""

import re
from pathlib import Path

import pytest
from test_delphi import enforced
from test_runner import Responses

from comitia import api, contract, runner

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


def test_migrated_pricing_panel(project):
    from comitia.settings import SettingsError, load_settings

    project.write(".comitia.yml", "approval: strict\npanels: {pricing: {}}\n")
    with pytest.raises(SettingsError, match="panels"):
        load_settings(project.root)
    project.write(".comitia.yml", "approval: strict\n")
    project.write("recipes/pricing.yml", (ROOT / "docs/examples/pricing.yml").read_text())
    spec = api.load(project.root, "pricing")
    p, inputs = api.check(
        project.root,
        "pricing",
        spec,
        [],
        goal="Should we offer annual billing?",
        preflight=enforced,
    )
    assert p.approval == "strict" and p.visibility == "private"
    shown = api.present(p, inputs, lambda text: None)
    run = api.start(p, inputs, shown, lambda policy: "fixture")
    script = Responses(
        '{"to":["cto"],"question":"Cost?"}',
        "Two weeks",
        '{"to":["founder"],"question":"Demand?"}',
        "Unclear",
        '{"final":"Test demand first."}',
    )
    assert runner.execute(run, ask=script)["status"] == "done"
    assert "Two weeks" not in script.prompts[3]
    assert api.report(run)["outputs"]["answer"]["value"] == "Test demand first."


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
    for command in ("run", "resume", "post", "dismiss"):
        assert f"comitia {command}" in skill
    run = example(project, "src/comitia/skill/SKILL.md", goal="roll out?")
    replies = Responses("risk", "cost", "limit", "pilot", '{"minutes":"pilot"}')
    assert runner.execute(run, ask=replies)["status"] == "done"
    assert api.report(run)["outputs"]["minutes"]["value"] == "pilot"


def test_local_documentation_links():
    pages = [
        *sorted(ROOT.glob("*.md")),
        *sorted((ROOT / "docs").rglob("*.md")),
        ROOT / "src/comitia/skill/SKILL.md",
    ]
    for page in pages:
        for target in re.findall(r"\]\(([^)]+)\)", page.read_text()):
            if "://" not in target:
                path = (page.parent / target.split("#")[0]).resolve()
                assert path.is_relative_to(ROOT) and path.exists(), (page.name, target)


def test_recipe_reference_coverage():
    text = (ROOT / "docs/recipes.md").read_text().split("## YAML reference\n", 1)[1]
    for model in (
        contract.Recipe,
        contract.Participant,
        contract.Lead,
        contract.Synthesizer,
        contract.CapacityCandidate,
        contract.Exchange,
        contract.Output,
    ):
        for field in model.model_fields:
            assert f"`{field}`" in text, (model.__name__, field)
    for source, kinds in contract.SOURCES.items():
        for name in {source, *kinds}:
            assert f"`{name}`" in text, (source, name)


def test_release_version():
    import tomllib

    import comitia

    data = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert comitia.__version__ == data["project"]["version"]
    changelog = (ROOT / "CHANGELOG.md").read_text()
    import json

    manifest = json.loads((ROOT / ".release-please-manifest.json").read_text())["."]
    assert re.search(r"^## \[v?" + re.escape(manifest) + r"\]", changelog, re.MULTILINE)
    if manifest != comitia.__version__:
        assert (manifest, comitia.__version__) == ("0.8.0", "2.0.0")
        assert "## [2.0.0]" not in changelog
    assert "## Upgrading to Comitia 2" in changelog
    assert "(README.md#upgrading-from-0x)" in changelog


def test_runtime_install_help_targets_the_build_version(monkeypatch):
    from comitia import __version__, host

    monkeypatch.setattr(host, "on_path", lambda: False)
    assert f"uv tool install comitia=={__version__}" == host.INSTALL
    assert "comitia.git@COMMIT" in host.INSTALL_HELP
    assert "comitia-v2" not in host.INSTALL_HELP
    assert host.INSTALL in host.INSTALL_HELP and "uv tool install ." in host.INSTALL_HELP


def test_readme_links_work_outside_the_repository():
    """The same README is published as the package description on PyPI."""
    readme = (ROOT / "README.md").read_text()
    targets = re.findall(r'(?:\]\(|src=")([^)"\s]+)', readme)
    assert targets
    assert [url for url in targets if not url.startswith(("https://", "#"))] == []


def test_first_run_uses_the_published_channel_or_a_checkout():
    guide = (ROOT / "README.md").read_text().split("## First run")[1].split("\n## ")[0]
    assert "\nuv tool install comitia\n" in guide and "uv tool install ." in guide
    assert "comitia-v2" not in guide


@pytest.mark.parametrize("name", ["pr-review", "pr-review-light"])
def test_review_guidance_uses_the_two_claim_severities(name):
    prompt = api.load(ROOT, name).synthesizer.instructions
    assert "blockers first" in prompt and "advice" in prompt
    assert "fixed soon" not in prompt and "Out of scope" not in prompt
