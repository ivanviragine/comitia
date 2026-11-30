"""comitia.api: the library entry point for consultations and panels."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest
from discussion.test_panel import PanelRunner, _spec

from comitia import api
from comitia.discussion import api as discussion
from comitia.discussion import converse
from comitia.discussion import panel as panel_service


def test_every_name_it_lists_imports() -> None:
    module = importlib.import_module("comitia.api")
    assert sorted(module.__all__) == module.__all__
    for name in module.__all__:
        assert getattr(module, name) is not None, name
    star: dict[str, object] = {}
    exec("from comitia.api import *", star)
    assert set(module.__all__) <= set(star)


def test_its_functions_are_the_engines_own() -> None:
    assert api.panel is discussion.panel
    assert api.continue_panel is discussion.continue_panel
    assert api.read_panel is discussion.read_panel
    assert api.read_conversation is discussion.read_conversation
    assert api.render_panel_transcript is panel_service.render_panel_transcript
    assert api.converse is converse.run_conversation
    assert api.ConverseParticipant is converse.Participant
    assert api.ConverseRole is converse.Role


def test_it_runs_a_panel_of_two_members(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runner = PanelRunner(
        {
            "lead": ["Is it priced right?\nNEXT: ASK @cto @founder", "It is.\nNEXT: DONE"],
            "cto": ["Too cheap."],
            "founder": ["About right."],
        }
    )
    monkeypatch.setattr(panel_service, "HeadlessTurnRunner", lambda: runner)
    spec = _spec(tmp_path)
    spec = spec.model_copy(update={"members": spec.members[:2]})
    seen: list[api.EventType] = []
    events = tmp_path / "events.jsonl"

    result = api.panel(spec, on_event=lambda event: seen.append(event.type), events_path=events)

    assert isinstance(result, api.PanelResult)
    assert result.answered and result.final_answer == "It is."
    assert [turn.sender for turn in result.turns] == ["lead", "cto", "founder", "lead"]
    assert seen[0] is api.EventType.CONVERSATION_STARTED
    assert seen[-1] is api.EventType.CONVERSATION_FINISHED
    assert api.read_panel(spec, events).final_answer == "It is."
