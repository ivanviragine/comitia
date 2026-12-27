import pytest
from conftest import fake_preflight
from test_binding import DIRECT

from comitia import contract, plan


def test_file_is_bound_and_rechecked(project):
    path = project.write("personas/skeptic.md", "Question every claim.")
    spec = contract.parse(
        DIRECT.replace("tool: claude", "tool: claude, instructions: personas/skeptic.md")
    )

    def check():
        return plan.bind(project.root, "review", spec, [], goal="test", preflight=fake_preflight)

    p, inputs = check()
    assert inputs.instructions == {"reader": "Question every claim."}
    assert "Question every claim." in plan.render(p, inputs.instructions)
    path.write_text("Now agree.")
    assert plan.recheck(p, inputs, preflight=fake_preflight).refusals
    path.unlink()
    with pytest.raises(plan.PlanError, match="instructions file"):
        check()
    path.symlink_to(project.home / "outside.md")
    with pytest.raises(plan.PlanError, match="relative"):
        check()


def test_literal_instructions(project):
    for text in ["Read the contract.", "Read README.md", "a long prompt " * 100, "first\nsecond"]:
        assert plan._instructions(project.root, text) == text


def test_names_with_spaces_and_extensionless_files(project):
    for name in ["prompts/review rules.md", "rules without suffix", "checks"]:
        project.write(name, "Read me")
        assert plan._instructions(project.root, name) == "Read me"


def test_prose_can_exceed_a_filesystem_component(project, monkeypatch):
    from pathlib import Path

    def lookup(_):
        raise OSError("File name too long")

    monkeypatch.setattr(Path, "is_file", lookup)
    text = "Review all changes carefully. " * 11
    assert plan._instructions(project.root, text) == text
