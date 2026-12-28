"""A stand-in for crossby's engine, so the whole flow runs without calling a model."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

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
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Project:
    root = tmp_path / "proj"
    (root / ".git").mkdir(parents=True)
    home = tmp_path / "userhome"
    home.mkdir()
    monkeypatch.setenv(store.HOME_ENV, str(tmp_path / "comitia-home"))
    monkeypatch.setattr(service.api, "preflight", fake_preflight)
    # The simulated terminal must not inherit its test runner’s host markers.
    monkeypatch.delenv("AI_AGENT", raising=False)
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    monkeypatch.delenv("CODEX_SANDBOX", raising=False)
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    # As when an agent runs the plain command Claude Code's rule matches, in a
    # Claude Code started in this project, on a machine with no managed settings.
    monkeypatch.setattr(host, "_invocation", lambda: ("/usr/local/bin/comitia", "/bin/zsh"))
    monkeypatch.setattr(
        host,
        "_host",
        lambda: host.Host(root.resolve()) if os.environ.get("CLAUDECODE") == "1" else None,
    )
    monkeypatch.setattr(host, "_MANAGED", ())
    # No agent above the tests unless one says so; Claude Code's own checks still apply.
    # Nor any unread parent: the tests' answers never depend on what runs them.
    monkeypatch.setattr(host, "nearest_agent", lambda: None)
    monkeypatch.setattr(host, "agent_ancestors", lambda: ())
    monkeypatch.setattr(host, "_parents_unreadable", lambda: False)
    monkeypatch.setattr(host, "under_agent", lambda env=None: False)
    # setup never touches the real Codex configuration.
    monkeypatch.setattr(host, "setup_codex", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(host, "setup_antigravity", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(host, "setup_cursor", lambda *_args, **_kwargs: [])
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
