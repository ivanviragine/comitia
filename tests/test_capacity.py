"""Quota planning and approval use the same bounded schedule as the v2 runner."""

from datetime import UTC, datetime
from unittest.mock import Mock

import pytest
from crossby import api
from test_delphi import enforced
from test_runner import Responses

from comitia import capacity, contract, engine, plan, records, runner, web

PANEL = """participants:
  first:
    tool: grok
    model: composer-2.5
    capacity_candidates:
      - {tool: antigravity-cli, model: gemini-4-neon}
  second: {tool: grok, model: composer-2.5}
  third: {tool: codex, model: gpt-6}
lead: {human: true, authority: decide}
exchange: {type: panel, max_rounds: 2, visibility: shared}
synthesizer: {tool: grok, model: composer-2.5, inputs: [shared_turns]}
outputs:
  decision: {source: lead, type: decision, primary: true}
  notes: {source: synthesizer, type: summary}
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


@pytest.fixture
def quota(monkeypatch):
    remaining = {"grok": 80, "antigravity-cli": 80, "codex": 60}

    def probe(targets, **_):
        return [
            _quota(
                target,
                remaining[target.tool.value],
                4 if target.tool is api.AIToolID.GROK else 15,
                datetime.now(UTC),
            )
            for target in targets
        ]

    monkeypatch.setattr(api, "preview_capacity", Mock(side_effect=probe))
    return remaining


def check(project, text=PANEL):
    return plan.bind(
        project.root, "panel", contract.parse(text), [], goal="go?", preflight=enforced
    )


def test_fixed_seats_and_synthesizer_share_one_pool(project, quota):
    p, _ = check(project)
    assert not p.refusals and p.max_sessions == 14
    assert p.capacity_seats == {"first"}
    [pool] = p.capacity.pools
    assert pool.seats == ["first", "second", "synthesizer"]
    assert pool.sessions == pool.estimated_sessions == 10
    assert pool.demand == 40 and pool.remaining == 80
    assert any("third" in line for line in p.capacity.unknown)
    assert "Limiting window" in plan.render(p)
    assert p.preview()["capacity"]["pools"] and "capacity" not in p.dump()
    api.preview_capacity.assert_called_once()
    assert "providers:" not in contract.render(p.spec)
    quota["grok"] = 77
    refreshed, _ = check(project)
    assert refreshed.plan_id == p.plan_id
    assert refreshed.capacity.pools[0].remaining == 77
    project.write("recipes/panel.yml", PANEL)
    page = web.Service(project.root, can_approve=True, preflight=enforced)
    shown = page.check({"recipe": "panel", "goal": "go?"})
    assert shown["plan"]["capacity_lines"]


def test_recheck_wont_reseat_after_approval(project, quota):
    approved, inputs = check(project)
    run = engine.prepare(project.root, approved, inputs)
    quota["grok"] = 30
    proposed, _ = check(project)
    assert not proposed.refusals and proposed.seat("first").tool == "antigravity-cli"
    assert proposed.plan_id != approved.plan_id
    for resuming in (False, True):
        checked = plan.recheck(approved, inputs, preflight=enforced, resuming=resuming)
        assert not checked.refusals
    assert records.verify_plan(run).seat("first").tool == "grok"


def test_resume_counts_only_unfinished_calls_and_keeps_original_assignment(project, quota):
    p, inputs = check(project)
    quota["grok"] = 10
    # A chair who closes early leaves only two possible synthesis attempts.
    checked = plan.recheck(
        p,
        inputs,
        preflight=enforced,
        resuming=True,
        calls={"lead-0": {"state": "committed", "value": {"final": "done"}, "attempts": 1}},
    )
    assert not checked.refusals
    targets = api.preview_capacity.call_args.args[0]
    assert len(targets) == 1 and targets[0].workflow == capacity.REVIEW_WORKFLOW


def test_legacy_providers_do_not_exclude_candidates(project, quota):
    p, _ = check(project, PANEL.replace("[xai, google, openai]", "[xai, openai]"))
    assert not p.refusals and p.providers is None
    targets = api.preview_capacity.call_args.args[0]
    assert any(t.tool is api.AIToolID.ANTIGRAVITY_CLI for t in targets)


def test_allocation_search_samples_without_changing_seat_count(project, quota, monkeypatch):
    monkeypatch.setattr(capacity, "MAX_CAPACITY_ALLOCATIONS", 1)
    p, _ = check(project)
    assert "Compared 1 of 2 allocations" in plan.render(p)
    assert not p.refusals and p.max_sessions == 14


def test_large_assignment_is_repeatable_and_honors_explicit_counts(project, quota, monkeypatch):
    monkeypatch.setattr(capacity, "MAX_CAPACITY_ALLOCATIONS", 17)
    role = (
        "{tool: grok, model: grok-4.7, "
        "capacity_candidates: [{tool: antigravity-cli, model: gemini-4-neon}]}"
    )
    text = "participants:\n" + "".join(f"  reader{i}: {role}\n" for i in range(17))
    text += (
        "attempts: 5\nexchange: {type: discussion, max_rounds: 21}\n"
        "outputs: {record: {source: exchange, type: transcript}}\n"
    )
    first, _ = check(project, text)
    second, _ = check(project, text)
    assert not first.refusals
    assert first.capacity.total_allocations == 2**17
    assert first.capacity.searched_allocations == 17
    assert len(first.participants) == 17 and first.max_sessions == 17 * 21 * 5
    assert first.plan_id == second.plan_id
    with pytest.raises(ValueError):
        contract.parse(text.replace("attempts: 5", "attempts: 0"))


def test_low_quota_is_advisory_and_fixed_recipes_skip_probes(project, quota):
    p, _ = project.plan()
    assert p.capacity is None
    api.preview_capacity.assert_not_called()
    quota.update({"grok": 0, "antigravity-cli": 0})
    low, _ = check(project)
    assert not low.refusals and low.capacity.exceeded
    assert "exceeds current quota" in plan.render(low)


def test_approved_assignment_is_probed_before_each_dispatch(project, quota, monkeypatch):
    text = """participants:
  analyst: {tool: grok, model: grok-4.7,
            capacity_candidates: [{tool: antigravity-cli, model: gemini-4-neon}]}
exchange: {type: independent}
outputs: {views: {type: responses, source: participants}}
"""
    p, inputs = check(project, text)
    assert not p.refusals
    run = engine.prepare(project.root, p, inputs)
    script = Responses("done")
    measure = Mock(return_value=())
    monkeypatch.setattr(api, "measure_capacity_charges", measure)
    assert runner.execute(run, ask=script)["status"] == "done"
    assert len(script.prompts) == 1
    measure.assert_called_once()
    other = engine.prepare(project.root, p, inputs)
    quota["grok"] = 0
    script.answers.append("still works")
    assert runner.execute(other, ask=script)["status"] == "done"
    assert "Quota is low" in str(runner.report(other)["diagnostics"])
    assert len(script.prompts) == 2


def test_unavailable_readings_use_the_configured_binding(project, quota):
    api.preview_capacity.side_effect = OSError("quota disconnected")
    proposed, _ = check(project)
    assert not proposed.refusals and proposed.seat("first").tool == "grok"
    assert "Quota probe failed" in plan.render(proposed)
    before = capacity.before_launch(proposed.seat("first"), project.root, "review")
    assert before.status == "unknown"


def test_human_candidate_and_empty_model_are_invalid():
    with pytest.raises(ValueError):
        contract.parse(
            PANEL.replace(
                "human: true", "human: true, capacity_candidates: [{tool: grok, model: a}]"
            )
        )
    with pytest.raises(ValueError):
        contract.parse(PANEL.replace("gemini-4-neon", "'  '"))


def test_missing_alternative_quota_is_explained(project, quota):
    quota["grok"] = 0
    p, _ = check(
        project, PANEL.replace("antigravity-cli, model: gemini-4-neon", "codex, model: gpt-6")
    )
    assert not p.refusals and p.seat("first").tool == "codex"
    assert "No verified model mapping" in plan.render(p)


def test_skip_releases_quota_before_browser_approval(project, quota):
    text = """participants:
  analyst: {tool: grok, model: grok-4.7,
            capacity_candidates: [{tool: antigravity-cli, model: gemini-4-neon}]}
exchange: {type: independent}
outputs: {views: {type: responses, source: participants}}
"""
    p, inputs = check(project, text)
    run = engine.prepare(project.root, p, inputs)
    ledger = records.Ledger(run)
    ledger.begin("response-analyst", "analyst", "response", 2)
    run.update_state(status="stopped")
    quota["grok"] = 0
    page = web.Service(project.root, can_approve=True, preflight=enforced, spawn=lambda _: None)
    ref = str(run.id)
    assert page.resumption(ref, "retry")["resume_work"]["max_sessions"] == 1
    from comitia import service

    preview = page.resumption(ref, "skip")
    dry = service.preview_resume(run, preflight=enforced, uncertain="skip")
    assert not dry["refusals"] and dry["max_sessions"] == 0
    work = preview["resume_work"]
    assert work["max_sessions"] == 0 and work["missing"] == ["response-analyst"]
    assert not records.Ledger(run).data["calls"]["response-analyst"].get("skip")
    page.resume(ref, {"uncertain": "skip", "resume_work": work})
    assert records.Ledger(run).data["calls"]["response-analyst"]["skip"]


def test_shared_samples_do_not_serialize_other_providers(project, quota):
    import threading

    p, inputs = check(project)
    run = engine.prepare(project.root, p, inputs)
    worker = runner.Runner(run, Responses(), threading.Event())
    available = threading.Barrier(2, timeout=5)
    sample = threading.Lock()
    seen = []

    def shared():
        assert sample.acquire(blocking=False)
        try:
            if not seen:
                available.wait()
            seen.append(True)
        finally:
            sample.release()

    answers = dict(worker.batch({"first": shared, "second": shared, "third": available.wait}))
    assert list(answers) == ["first", "second", "third"] and len(seen) == 2


def test_retry_accounts_for_speaker_and_synthesis_quota(project, quota):
    from comitia import service

    text = """participants:
  analyst: {tool: grok, model: grok-4.7}
exchange: {type: independent}
attempts: 1
synthesizer:
  tool: grok
  model: grok-4.7
  capacity_candidates: [{tool: antigravity-cli, model: gemini-4-neon}]
  inputs: [responses]
outputs:
  summary: {source: synthesizer, type: summary}
"""
    approved, inputs = check(project, text)
    assert not approved.refusals, approved.refusals
    run = engine.prepare(project.root, approved, inputs)
    ledger = records.Ledger(run)
    ledger.begin("response-analyst", "analyst", "response", 1)
    ledger.finish("response-analyst", error="invalid")
    run.update_state(status="stopped")
    quota.update({"grok": 0, "antigravity-cli": 0})
    dry = service.preview_resume(run, preflight=enforced)
    assert dry["todo"] == ["response-analyst", "synthesis"] and dry["max_sessions"] == 2
    assert not dry["refusals"] and "Quota" in str(dry["changes"])
    quota.update({"grok": 100, "antigravity-cli": 100})
    service.resume(run, lambda _: "terminal", preflight=enforced)
    assert runner.execute(run, ask=Responses("new", '{"summary":"ok"}'))["status"] == "done"


def test_capacity_excludes_a_writer_with_no_selected_material(project, quota):
    quota.update({"grok": 0, "antigravity-cli": 0})
    spec = """participants:
  analyst: {tool: codex, model: gpt-6}
exchange: {type: independent}
synthesizer:
  tool: grok
  model: grok-4.7
  capacity_candidates: [{tool: antigravity-cli, model: gemini-4-neon}]
  inputs: [material]
outputs:
  record: {source: participants, type: responses}
  summary: {source: synthesizer, type: summary, primary: true}
"""
    missing, _ = check(project, spec)
    assert not missing.refusals
    supplied, _ = plan.bind(
        project.root,
        "panel",
        contract.parse(spec),
        [project.root / "PRD.md"],
        goal="go?",
        preflight=enforced,
    )
    assert not supplied.refusals and supplied.capacity.exceeded


def test_capacity_excludes_judging_a_review_with_no_claims(project, quota):
    spec = contract.parse("""participants:
  reader:
    tool: grok
    model: grok-4.7
    capacity_candidates: [{tool: antigravity-cli, model: gemini-4-neon}]
exchange: {type: independent}
attempts: 1
outputs:
  issues: {source: participants, type: findings}
""")
    material = [project.root / "PRD.md"]
    current, inputs = plan.bind(project.root, "panel", spec, material, preflight=enforced)
    first = engine.prepare(project.root, current, inputs)
    assert runner.execute(first, ask=Responses("[]"))["status"] == "done"
    next_plan, _ = plan.bind(
        project.root, "panel", spec, material, prior=first.id, preflight=enforced
    )
    assert not next_plan.refusals
    assert sum(pool.sessions for pool in next_plan.capacity.pools) == 1
    changed = contract.parse(spec.model_dump_json().replace('"grok-4.7"', '"custom"'))
    changed.participants["reader"] = changed.participants["reader"].model_copy(
        update={"tool": "codex", "capacity_candidates": ()}
    )
    for ref in ("last", first.id):
        fresh, _ = plan.bind(
            project.root, "panel", changed, material, prior=ref, preflight=enforced
        )
        assert not fresh.refusals and fresh.seat("reader").tool == "codex"



@pytest.mark.parametrize("role", ["synthesizer", "delphi"])
def test_quota_cannot_override_missing_isolation(project, quota, role):
    from conftest import fake_preflight

    chosen = (
        "tool: grok, model: grok-4.7, "
        "capacity_candidates: [{tool: antigravity-cli, model: gemini-4-neon}]"
    )
    if role == "synthesizer":
        text = f"""participants: {{reader: {{human: true}}}}
exchange: {{type: independent}}
require_blocked: [reads_outside_workspace]
synthesizer: {{{chosen}, inputs: [responses]}}
outputs: {{result: {{type: summary, source: synthesizer}}}}
"""
    else:
        text = f"""participants: {{a: {{{chosen}}}, b: {{human: true}}}}
exchange: {{type: delphi, minimum: 2}}
outputs: {{result: {{type: aggregate, source: exchange}}}}
"""
    blocked, _ = plan.bind(
        project.root, "quota", contract.parse(text), [], goal="go?", preflight=fake_preflight
    )
    assert any("cannot keep its reads" in r for r in blocked.refusals)
    api.preview_capacity.assert_not_called()
    # A tool that can enforce both constraints remains eligible.
    possible, _ = check(project, text)
    assert not possible.refusals, possible.refusals


@pytest.mark.parametrize("role", ["synthesizer", "respondent"])
def test_claude_candidates_respect_isolation_and_shared_limits(project, monkeypatch, role):
    """Use Crossby's real model mapping with a controlled native quota reading."""
    from datetime import timedelta

    from crossby.models.usage import AccountUsage
    from crossby.services import capacity as provider

    usage = {"five_hour": 20, "seven_day": 60, "seven_day_sonnet": 100}

    def read(scopes):
        now = datetime.now(UTC)
        return {
            scope: AccountUsage(
                source="claude get_usage",
                status=api.UsageStatus.AVAILABLE,
                observed_at=now,
                account_key="verified",
                windows=tuple(
                    api.QuotaWindow(
                        name=name,
                        pool_id="claude-code",
                        window_id=name,
                        used_percent=used,
                        resets_at=now + timedelta(hours=1),
                    )
                    for name, used in usage.items()
                ),
            )
            for scope in scopes
        }

    monkeypatch.setattr(provider, "read_capacity_usage", read)
    monkeypatch.setattr(provider, "claude_subscription_context", lambda _: True)
    choice = (
        "tool: claude, model: claude-sonnet-5.6, "
        "capacity_candidates: [{tool: claude, model: claude-opus-5.6}]"
    )
    if role == "synthesizer":
        recipe = f"""participants: {{reader: {{human: true}}}}
exchange: {{type: independent}}
require_blocked: [reads_outside_workspace]
synthesizer: {{{choice}, inputs: [responses]}}
outputs: {{result: {{type: summary, source: synthesizer}}}}
"""
        seats = ["synthesizer"]
    else:
        recipe = f"""participants: {{a: {{{choice}}}, b: {{{choice}}}}}
exchange: {{type: delphi, minimum: 2}}
outputs: {{result: {{type: aggregate, source: exchange}}}}
"""
        seats = ["a", "b"]
    approved, inputs = check(project, recipe)
    assert not approved.refusals, approved.refusals
    assert len(approved.capacity.pools) == 2
    for pool in approved.capacity.pools:
        assert pool.seats == seats and pool.demand is None
    for who in seats:
        seat = approved.seat(who)
        assert seat.model == "claude-opus-5.6"
        assert not seat.project and seat.folder == "own"
        assert seat.restrictions["reads_outside_workspace"] == "enforced"

    workspace = project.root.parent / "isolated"
    workspace.mkdir()
    seat = approved.seat(seats[0])
    assert capacity.before_launch(seat, workspace, "review").status == "available"
    usage["seven_day"] = 100
    assert not capacity.has_headroom(capacity.before_launch(seat, workspace, "review"))
    assert not plan.recheck(approved, inputs, preflight=enforced).refusals
    assert not check(project, recipe)[0].refusals


@pytest.mark.parametrize("visibility", ["shared", "private"])
def test_prior_quota_counts_only_eligible_judges(project, quota, visibility):
    from test_claims import CLAIM
    from test_runner import ByRole

    from comitia import service

    spec = contract.parse(f"""participants:
  reader: {{tool: codex, model: gpt-6}}
  peer:
    tool: grok
    model: grok-4.7
    capacity_candidates: [{{tool: antigravity-cli, model: gemini-4-neon}}]
exchange: {{type: independent, visibility: {visibility}}}
attempts: 1
outputs: {{issues: {{source: participants, type: findings}}}}
""")
    material = [project.root / "PRD.md"]
    p, inputs = plan.bind(project.root, "review", spec, material, preflight=enforced)
    first = engine.prepare(project.root, p, inputs)
    answers = ByRole(reader=Responses(CLAIM), peer=Responses("[]"))
    assert runner.execute(first, ask=answers)["status"] == "done"
    p, inputs = plan.bind(
        project.root, "review", spec, material, prior=first.id, preflight=enforced
    )
    assert not p.refusals, p.refusals
    assert sum(pool.sessions for pool in p.capacity.pools) == (2 if visibility == "shared" else 1)
    run = engine.prepare(project.root, p, inputs)
    ledger = records.Ledger(run)
    ledger.begin("claims-peer", "peer", "claims", 1)
    ledger.finish("claims-peer", value=[])
    run.update_state(status="stopped")
    quota.update({"grok": 0, "antigravity-cli": 0})
    preview = service.preview_resume(run, preflight=enforced)
    assert not preview["refusals"]
    assert ("judge-peer" in preview["todo"]) == (visibility == "shared")


def test_sampling_can_split_identical_choices_across_quota_pools(project, quota, monkeypatch):
    monkeypatch.setattr(capacity, "MAX_CAPACITY_ALLOCATIONS", 4)
    quota.update({"grok": 4, "antigravity-cli": 45})
    role = (
        "{tool: grok, model: grok-4.7, "
        "capacity_candidates: [{tool: antigravity-cli, model: gemini-4-neon}]}"
    )
    text = "participants:\n" + "".join(f"  reader{i}: {role}\n" for i in range(4))
    text += (
        "attempts: 1\nexchange: {type: independent}\n"
        "outputs: {record: {source: participants, type: responses}}\n"
    )
    p, _ = check(project, text)
    assert not p.capacity.exceeded
    assert [seat.tool for seat in p.participants].count("grok") == 1


def test_exceeded_choices_prefer_the_smallest_shortfall(project, quota):
    quota.update({"grok": 39, "antigravity-cli": 0})
    p, _ = check(project)
    assert not p.refusals and p.capacity.exceeded
    assert p.seat("first").tool == "grok"


def test_large_panel_budget_counts_rounds_without_expanding_them(project, quota):
    from comitia import service

    text = PANEL.replace("max_rounds: 2", "max_rounds: 1000000")
    p, inputs = check(project, text)
    assert not p.refusals and p.max_sessions == 6000002
    assert sum(pool.sessions for pool in p.capacity.pools) == 4000002
    run = engine.prepare(project.root, p, inputs)
    ledger = records.Ledger(run)
    ledger.begin("lead-0", "lead", "dispatch", 2)
    ledger.finish("lead-0", value={"to": ["first"], "question": "go?"})
    run.update_state(status="stopped")
    work = service.preview_resume(run, preflight=enforced)
    assert work["max_sessions"] == 5999998
    assert "reply-1-first (999999 rounds)" in work["todo"]


def test_sample_includes_known_available_choices_even_when_one_is_listed_last(project, quota):
    quota["antigravity-cli"] = 0
    grok, agy = "tool: grok, model: grok-4.7", "tool: antigravity-cli, model: gemini-4-neon"
    text = "participants:\n"
    for i in range(13):
        primary, backup = (agy, grok) if i == 11 else (grok, agy)
        text += f"  reader{i}: {{{primary}, capacity_candidates: [{{{backup}}}]}}\n"
    text += (
        "attempts: 1\nexchange: {type: independent}\n"
        "outputs: {record: {source: participants, type: responses}}\n"
    )
    p, _ = check(project, text)
    assert p.capacity.searched_allocations == 4096
    assert all(seat.tool == "grok" for seat in p.participants)
