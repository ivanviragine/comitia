"""Whole-panel allocation, launch recheck, and approved resume."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import Mock

import pytest
from conftest import Project
from crossby import api

from comitia import engine, recipe, store
from comitia.plan import Plan

PANEL = """\
format: panel
participants:
  - id: first
    tool: grok
    model: composer-2.5
    capacity_candidates:
      - {tool: antigravity-cli, model: gemini-4-argon}
  - {id: second, tool: grok, model: composer-2.5}
  - {id: third, tool: codex, model: gpt-6}
limits: {max_rounds: 2}
providers: [xai, google, openai]
"""


def _quota(
    target: api.CapacityTarget, remaining: float, forecast: float, observed_at: datetime
) -> api.CapacityPreview:
    if target.tool is api.AIToolID.CODEX:
        return api.CapacityPreview(
            target=target, status="unknown", reason="No verified model mapping."
        )
    window = api.CapacityWindow(
        reading=api.QuotaWindow(name="Included", period="weekly", used_percent=100 - remaining),
        pool_key=target.tool.value,
        window_id="test-week",
        account_verified=True,
        stable_pool=True,
        can_measure_account_delta=True,
        remaining_percent=remaining,
        estimate=api.CapacityEstimate(
            quantity=forecast,
            unit="percentage_points",
            sample_count=7,
            source="account_delta",
            confidence="low",
        ),
        fit="fits" if forecast <= remaining else "exceeds",
    )
    return api.CapacityPreview(
        target=target,
        status="available",
        source="fixture quota",
        observed_at=observed_at,
        windows=(window,),
        limiting_window=window,
    )


def test_plan_combines_fixed_seats_writer_and_bounded_rounds(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    project.write("recipes/capacity.yml", PANEL)
    observed = datetime(2026, 12, 1, tzinfo=UTC)
    remaining = 64.0

    def quota(targets: tuple[api.CapacityTarget, ...], **_: object) -> list[api.CapacityPreview]:
        return [
            _quota(target, remaining, 4 if target.tool is api.AIToolID.GROK else 15, observed)
            for target in targets
        ]

    read = Mock(side_effect=quota)
    monkeypatch.setattr(api, "preview_capacity", read)
    plan, _inputs = project.plan(name="capacity")
    assert plan.refusals == []
    assert plan.seat("first").tool == plan.writer.tool == "grok"
    assert plan.capacity is not None
    assert plan.max_sessions == 18
    [pool] = plan.capacity.pools
    assert pool.seats == ["first", "second", "writer"]
    assert pool.sessions == 14
    assert pool.estimated_sessions == 8
    assert pool.demand == 32
    assert pool.continuation_demand == 24
    assert pool.confidence == "low"
    assert pool.observed_at == observed
    assert any("third" in detail for detail in plan.capacity.unknown)
    assert "pool unverified" in " ".join(plan.capacity.unknown)
    assert "capacity" in plan.preview() and "capacity" not in plan.dump()
    read.assert_called_once()

    remaining = 61.0
    observed = datetime(2026, 12, 2, tzinfo=UTC)
    updated, _inputs = project.plan(name="capacity")
    assert updated.plan_id == plan.plan_id
    assert updated.capacity is not None and updated.capacity.limiting_window is not None
    assert updated.capacity.limiting_window.observed_at == observed
    assert (
        recipe.parse(recipe.render(recipe.parse(PANEL, name="example")), name="roundtrip")
        .participants[0]
        .capacity_candidates
    )


def test_pool_overrun_selects_other_binding_and_resume_declines_to_reseat(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    project.write("recipes/capacity.yml", PANEL)
    grok = 96.0

    def quota(targets: tuple[api.CapacityTarget, ...], **_: object) -> list[api.CapacityPreview]:
        return [
            _quota(
                target,
                grok if target.tool is api.AIToolID.GROK else 80,
                8 if target.tool is api.AIToolID.GROK else 14,
                datetime.now(UTC),
            )
            for target in targets
        ]

    monkeypatch.setattr(api, "preview_capacity", quota)
    approved, inputs = project.plan(name="capacity")
    assert approved.seat("first").tool == "grok" and approved.refusals == []
    run = engine.prepare(project.root, approved, inputs)
    grok = 28.0
    proposed, _ = project.plan(name="capacity")
    assert proposed.refusals == []
    assert proposed.seat("first").tool == proposed.writer.tool == "antigravity-cli"
    assert proposed.plan_id != approved.plan_id
    ask, panel = Mock(), Mock()
    for resume in (False, True):
        result = engine.execute(run, ask=ask, panel=panel, resume=resume)
        assert result["status"] == "failed"
        assert "exceeds current quota" in result["reason"]
    ask.assert_not_called()
    panel.assert_not_called()
    saved = Plan.model_validate(store.read_json(run.plan))
    assert saved.seat("first").tool == saved.writer.tool == "grok"
    assert saved.plan_id == approved.plan_id


def test_constructor_rejects_candidate_outside_provider_allowlist(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    project.write(
        "recipes/capacity.yml",
        PANEL.replace("providers: [xai, google, openai]", "providers: [xai, openai]"),
    )
    now = datetime.now(UTC)

    def quota(targets: tuple[api.CapacityTarget, ...], **_: object) -> list[api.CapacityPreview]:
        assert all(target.tool is not api.AIToolID.ANTIGRAVITY_CLI for target in targets)
        return [_quota(target, 65, 5, now) for target in targets]

    monkeypatch.setattr(api, "preview_capacity", quota)
    plan, _ = project.plan(name="capacity")
    assert plan.refusals == []
    assert plan.seat("first").tool == "grok"


def test_an_overlarge_allocation_space_is_refused_before_approval(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    from comitia import plan as planning

    monkeypatch.setattr(planning, "MAX_CAPACITY_ALLOCATIONS", 1)
    project.write("recipes/capacity.yml", PANEL)
    observed = datetime.now(UTC)
    monkeypatch.setattr(
        api,
        "preview_capacity",
        lambda targets, **_: [_quota(target, 75, 5, observed) for target in targets],
    )
    plan, _ = project.plan(name="capacity")
    assert plan.capacity is not None
    assert plan.capacity.searched_allocations == 0
    assert plan.capacity.total_allocations == 2
    assert "Compared 0 of 2 allocations" in planning.render(plan)
    assert any("exceed the exact preview limit" in reason for reason in plan.refusals)
