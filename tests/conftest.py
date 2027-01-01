"""A stand-in for crossby's engine, so the whole flow runs without calling a model."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from crossby.api import (
    AskRequest,
    CliProvenance,
    PreflightReport,
    Restriction,
    RestrictionChannel,
    RestrictionState,
)

from comitia import engine, host, runner, service, store
from comitia import plan as planning

RECIPE = """participants:
  claude: {tool: claude, model: claude-opus-5-5, effort: high}
  gemini: {tool: antigravity-cli, model: gemini-helium, effort: high}
exchange: {type: independent}
outputs:
  issues: {source: participants, type: findings}
providers: [anthropic, google]
"""


def fake_preflight(request: AskRequest, *, resumed: bool = False) -> PreflightReport:
    # As in crossby: only Antigravity changes its profile when search commands are allowed.
    loosened = request.allow_search_commands and request.backend.tool.value == "antigravity-cli"
    writes = RestrictionState.NOT_ENFORCED if loosened else RestrictionState.ENFORCED
    restrictions = (
        Restriction(channel=RestrictionChannel.FILE_EDITS, state=RestrictionState.ENFORCED),
        Restriction(channel=RestrictionChannel.SHELL_WRITES, state=writes),
        Restriction(
            channel=RestrictionChannel.READS_OUTSIDE_WORKSPACE,
            state=RestrictionState.NOT_ENFORCED,
            mechanism="the read tool opens any path",
        ),
    )
    return PreflightReport(
        provenance=CliProvenance(tool=request.backend.tool, installed_version="1.0.0"),
        restrictions=restrictions,
        unmet=tuple(
            item
            for item in restrictions
            if item.channel in request.require_blocked and not item.enforced
        ),
    )


class Project:
    def __init__(self, root: Path, home: Path) -> None:
        self.root = root
        self.home = home

    def write(self, name: str, text: str) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def link_recipes(self) -> Path:
        """Use a junction on Windows, which needs no symlink privilege."""
        folder = self.root / "recipes"
        elsewhere = folder.rename(self.root.parent / "linked")
        if os.name == "nt":
            import subprocess

            subprocess.run(
                ["cmd", "/d", "/c", "mklink", "/J", "recipes", r"..\linked"],
                cwd=self.root,
                check=True,
            )
        else:
            folder.symlink_to(elsewhere, target_is_directory=True)
        return elsewhere

    def plan(
        self,
        material: str = "PRD.md",
        *,
        name: str = "review",
        prior: str | None = None,
        goal: str | None = None,
    ) -> tuple[planning.Plan, planning.Inputs]:
        return service.check(
            self.root,
            name,
            service.load(self.root, name),
            [Path(material)],
            goal=goal,
            prior=int(prior) if prior else None,
            preflight=fake_preflight,
        )

    def run(self, answer: Any, material: str = "PRD.md", *, name: str = "review"):
        from test_runner import ByRole, Responses

        p, i = self.plan(material, name=name)
        assert not p.refusals
        folder = engine.prepare(self.root, p, i)
        ask = ByRole(
            **{
                s.id: Responses(json.dumps(answer("first", s.tool, "")["findings"]))
                for s in p.participants
            }
        )
        return folder, runner.execute(folder, ask=ask), ask


@pytest.fixture
def setup_checks(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """Keep setup tests independent of the developer's CLIs and account settings."""
    shared = Mock(spec=["inspect_setup", "format_setup"])
    shared.inspect_setup.return_value = {
        "product": "comitia",
        "platform": "Windows",
        "python": "3.14.0",
        "git": {"status": "not_installed", "version": None},
        "github": "unchecked",
        "features": {
            "skills": {"state": "available", "detail": "Project skills can be installed."},
            "AI recipes": {"state": "blocked", "detail": "Install a supported CLI."},
        },
        "tools": {
            "codex": {
                "binary": "codex",
                "status": "not_installed",
                "install": {"url": "https://github.com/openai/codex"},
            }
        },
    }
    shared.format_setup.return_value = "Windows · AI recipes blocked"
    monkeypatch.setattr(host, "import_module", Mock(return_value=shared))
    return shared


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Project:
    root = tmp_path / "proj"
    (root / ".git").mkdir(parents=True)
    home = tmp_path / "userhome"
    home.mkdir()
    monkeypatch.setenv(store.HOME_ENV, str(tmp_path / "comitia-home"))
    monkeypatch.setattr(service.api, "preflight", fake_preflight)
    monkeypatch.setattr(host, "on_path", lambda: True)
    monkeypatch.chdir(root)
    made = Project(root, home)
    made.write("recipes/review.yml", RECIPE)
    made.write("PRD.md", "# Spec\n\nGate 1 ships when ready.\nPanels are in release 1.\n")
    return made


@pytest.fixture(autouse=True)
def _isolate_usage(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    state = str(tmp_path_factory.getbasetemp() / "crossby-state")
    monkeypatch.setenv("XDG_STATE_HOME", state)
    monkeypatch.setenv("LOCALAPPDATA", state)
