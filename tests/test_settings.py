"""The project's `.comitia.yml`, and the approval preset it and a recipe give."""

from __future__ import annotations

from pathlib import Path

import pytest

from comitia.settings import SETTINGS_FILE, SettingsError, effective_approval, load_settings


def _write(root: Path, text: str) -> Path:
    path = root / SETTINGS_FILE
    path.write_text(text, encoding="utf-8")
    return path


def test_no_file_means_host(tmp_path: Path) -> None:
    assert load_settings(tmp_path).approval == "host"
    _write(tmp_path, "")
    assert load_settings(tmp_path).approval == "host"


def test_the_file_sets_the_preset(tmp_path: Path) -> None:
    _write(tmp_path, "approval: none\n")
    assert load_settings(tmp_path).approval == "none"
    _write(tmp_path, "approval: strict\npanels: {pricing: {lead: claude}}\n")
    settings = load_settings(tmp_path)
    assert settings.approval == "strict" and settings.panels == {"pricing": {"lead": "claude"}}


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        pytest.param("approval: maybe\n", "approval: Input should be", id="unknown-preset"),
        pytest.param("approval: host\ntheme: dark\n", "theme: Extra inputs", id="unknown-key"),
        pytest.param("approval: [host\n", "is not valid YAML", id="bad-yaml"),
        pytest.param("- host\n", "must be a mapping", id="not-a-mapping"),
    ],
)
def test_an_invalid_file_is_an_error_naming_it(tmp_path: Path, text: str, problem: str) -> None:
    path = _write(tmp_path, text)
    with pytest.raises(SettingsError) as raised:
        load_settings(tmp_path)
    assert str(path) in str(raised.value) and problem in str(raised.value)


@pytest.mark.parametrize(
    ("project", "recipe", "effective"),
    [
        ("none", "host", "host"),
        ("host", "none", "host"),
        ("strict", "none", "strict"),
        ("none", None, "none"),
        ("host", "strict", "strict"),
        ("strict", "strict", "strict"),
    ],
)
def test_a_recipe_only_tightens(project: str, recipe: str | None, effective: str) -> None:
    assert effective_approval(project, recipe) == effective  # type: ignore[arg-type]
