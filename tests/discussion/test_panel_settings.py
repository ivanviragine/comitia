"""comitia's own part of `converse` and `panel`: where panels are read, and approval."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from comitia import cli, host
from comitia.discussion import converse

from .test_converse import FakeRunner
from .test_converse_cmd import CONSULTING
from .test_converse_cmd import _invoke as _converse
from .test_panel import PanelRunner
from .test_panel_cmd import RECIPE, _invoke, _project, _use

# The same recipe, as `.comitia.yml` holds it (no `version:`, which is crossby's).
SETTINGS = RECIPE.replace("version: 1\n", "approval: host\n")


def _answers(root: Path) -> PanelRunner:
    return PanelRunner(
        {
            root.name: ["Q?\nNEXT: ASK @all", "Both agree.\nNEXT: DONE"],
            "cto": ["Yes."],
            "founder": ["Also yes."],
        }
    )


def test_panels_in_comitia_yml_are_used_and_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path, RECIPE.replace("pricing:", "old:"))
    (root / ".comitia.yml").write_text(SETTINGS)
    _use(monkeypatch, _answers(root))

    result = _invoke(root, "pricing", "-g", "Would it sell?", "--output-dir", str(root / "out"))

    assert result.exit_code == 0, result.output
    assert f"recipe:     {root / '.comitia.yml'}" in result.stderr
    # .comitia.yml has panels, so .crossby.yml is not read: its `old` panel is not there.
    missing = _invoke(root, "old", "-g", "g")
    assert missing.exit_code == 1
    assert "No panel named 'old' in" in missing.output and ".comitia.yml" in missing.output


def test_panels_in_crossby_yml_alone_are_used_and_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path, RECIPE)
    # A .comitia.yml without panels does not hide the ones in .crossby.yml.
    (root / ".comitia.yml").write_text("approval: host\n")
    _use(monkeypatch, _answers(root))

    result = _invoke(root, "pricing", "-g", "Would it sell?", "--output-dir", str(root / "out"))

    assert result.exit_code == 0, result.output
    assert f"recipe:     {root / '.crossby.yml'}" in result.stderr


def test_an_invalid_panel_in_comitia_yml_names_the_file(tmp_path: Path) -> None:
    root = _project(tmp_path, RECIPE)
    (root / ".comitia.yml").write_text(SETTINGS.replace("max_rounds: 2", "max_rounds: 0"))

    result = _invoke(root, "pricing", "-g", "g")

    assert result.exit_code == 1
    flat = " ".join(result.output.split())
    assert ".comitia.yml: panel `pricing` is not valid: max_rounds" in flat


# -- approval ------------------------------------------------------------------------------


def _strict(root: Path) -> None:
    (root / ".comitia.yml").write_text("approval: strict\n")


def _no_approval_here(monkeypatch: pytest.MonkeyPatch) -> None:
    """An agent with no approval path: no terminal, and the host cannot ask."""
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    monkeypatch.setattr(host, "refusal", lambda *_args, **_kwargs: "nothing here can ask")


def _sessions(monkeypatch: pytest.MonkeyPatch, replies: list[str]) -> FakeRunner:
    fake = FakeRunner(replies)
    monkeypatch.setattr(converse, "HeadlessTurnRunner", lambda: fake)
    return fake


def test_under_strict_a_converse_nobody_approved_starts_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _strict(tmp_path)
    _no_approval_here(monkeypatch)
    fake = _sessions(monkeypatch, list(CONSULTING))

    result = _converse(tmp_path, "converse", "claude", "codex", "-g", "x", "--json")

    assert result.exit_code == cli.EXIT_NOT_APPROVED == 3, result.output
    assert json.loads(result.stdout)["error"] == "nothing here can ask"
    assert fake.calls == [] and not (tmp_path / ".crossby").exists()


def test_under_strict_the_users_own_approval_runs_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _strict(tmp_path)
    asked: list[str] = []
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    monkeypatch.setattr(cli, "_confirm", lambda question: asked.append(question) or True)
    _sessions(monkeypatch, list(CONSULTING))

    result = _converse(tmp_path, "converse", "claude", "codex", "-g", "x", "-q")

    assert result.exit_code == 0, result.output
    assert asked == ["Start this consultation?"]


@pytest.mark.parametrize("preset", [None, "host", "none"])
def test_under_host_and_none_converse_never_asks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, preset: str | None
) -> None:
    if preset is not None:
        (tmp_path / ".comitia.yml").write_text(f"approval: {preset}\n")
    _no_approval_here(monkeypatch)
    monkeypatch.setattr(cli, "_approve", pytest.fail)
    _sessions(monkeypatch, list(CONSULTING))

    result = _converse(tmp_path, "converse", "claude", "codex", "-g", "x", "-q")

    assert result.exit_code == 0, result.output


def test_under_strict_a_panel_nobody_approved_provisions_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path, RECIPE)
    _strict(root)
    _no_approval_here(monkeypatch)
    fake = _use(monkeypatch, _answers(root))
    provisioned: list[object] = []
    monkeypatch.setattr("crossby.api.provision", lambda spec: provisioned.append(spec))

    result = _invoke(root, "pricing", "-g", "g", "--output-dir", str(root / "out"))

    assert result.exit_code == cli.EXIT_NOT_APPROVED, result.output
    assert all(not calls for calls in fake.requests.values())
    assert provisioned == [] and not (root / "out").exists()


def test_setup_asks_before_converse_and_panel() -> None:
    assert {"converse", "panel"} <= set(host.ASKED)


@pytest.mark.parametrize(
    ("command", "refused"),
    [
        ("comitia converse claude codex -g 'Is it sound?'", False),
        ("comitia panel pricing -g 'Would it sell?'", False),
        ("env comitia converse claude codex -g x", True),
        ("sh -c 'comitia panel pricing -g x'", True),
    ],
)
def test_the_hook_refuses_a_wrapped_converse_or_panel(command: str, refused: bool) -> None:
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})
    decision = host.hook_decision(payload)
    said = None if decision is None else decision["hookSpecificOutput"]["permissionDecision"]
    assert (said == "deny") is refused, decision
