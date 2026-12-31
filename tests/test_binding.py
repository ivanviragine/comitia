from pathlib import Path

import pytest
from conftest import fake_preflight

from comitia import contract, plan

DIRECT = """participants:
  reader: {tool: claude}
exchange: {type: independent}
outputs:
  views: {type: responses, source: participants}
"""


def test_approval_binds_inputs(tmp_path):
    spec = contract.parse(DIRECT)

    def resolve(paths=(), goal=None, recipe=spec):
        return plan.bind(
            tmp_path, "direct", recipe, list(paths), goal=goal, preflight=fake_preflight
        )[0]

    with pytest.raises(plan.PlanError):
        resolve()
    first = resolve(goal="compare")
    assert first.max_sessions == 2 and len(first.seats) == 1
    assert "primary" in plan.render(first)
    p = Path(tmp_path) / "draft"
    p.write_text("draft")
    second = resolve([p])
    p.write_text("updated")
    assert (
        len({first.plan_id, second.plan_id, resolve([p]).plan_id, resolve([p], "compare").plan_id})
        == 4
    )
    assert (
        resolve(goal="compare", recipe=contract.parse(DIRECT + "approval: strict")).plan_id
        != first.plan_id
    )
    assert not resolve(goal="compare", recipe=contract.parse(DIRECT + "providers: []")).refusals
    with pytest.raises(plan.PlanError):
        resolve(goal="compare", recipe=contract.parse(DIRECT + "parameters: {limit: integer}"))


def test_check_ordinary_and_explicitly_isolated_synthesizer(tmp_path):
    spec = contract.parse(
        DIRECT.replace("tool: claude", "human: true").replace(
            "responses, source: participants", "summary, source: synthesizer"
        )
        + "synthesizer: {tool: codex}\n"
    )
    p, i = plan.bind(tmp_path, "test", spec, [], goal="go", preflight=fake_preflight)
    r = plan.recheck(p, i, preflight=fake_preflight)
    assert not r.refusals and p.seat("synthesizer").folder == "project"
    isolated = contract.parse(
        contract.render(spec) + "require_blocked: [reads_outside_workspace]\n"
    )
    p, _ = plan.bind(tmp_path, "test", isolated, [], goal="go", preflight=fake_preflight)
    assert any("synthesizer" in reason for reason in p.refusals)


def test_recheck_matches_fresh_turn_preflight(tmp_path):
    spec = contract.parse("""participants:
  member: {tool: claude}
exchange: {type: consultation}
lead: {human: true, authority: moderate}
outputs:
  text: {type: answer, source: lead}
""")

    def probe(req, *, resumed=False):
        assert not resumed
        return fake_preflight(req)

    p, i = plan.bind(tmp_path, "test", spec, [], goal="ask", preflight=probe)
    assert not plan.recheck(p, i, preflight=probe).refusals


def test_mutated_inputs_are_refused(tmp_path):
    p, i = plan.bind(
        tmp_path, "direct", contract.parse(DIRECT), [], goal="go", preflight=fake_preflight
    )
    i.instructions["reader"] = "changed"
    assert plan.recheck(p, i, preflight=fake_preflight).refusals


def test_every_approved_plan_field_is_bound(project):
    from comitia import service, store

    p, inputs = plan.bind(
        project.root,
        "sample",
        contract.parse(DIRECT),
        [project.root / "PRD.md"],
        goal="sample",
        preflight=fake_preflight,
    )
    shown = service.present(p, inputs, lambda text: None)
    edits = {
        "origin": "new",
        "launch_key": "d" * 32,
        "version": 3,
        "plan_id": "different",
        "recipe": "other",
        "recipe_file": "other.yml",
        "root": str(project.home),
        "source": 4,
        "source_digest": "modified",
        "destination": {"pr": 12},
        "pr_revisions": [{"repo": "org/project", "pr": 12, "head": "abcd"}],
        "spec": contract.parse(DIRECT + "approval: strict"),
        "parameters": {"n": 1},
        "inputs_sha": "modified",
        "recipe_sha": "modified",
        "format": "discussion",
        "goal": "other",
        "prior": 1,
        "material": [],
        "seats": [],
        "companies": [],
        "providers": ["anthropic"],
        "require_blocked": [],
        "turn_timeout": 10,
        "max_sessions": 5,
        "warnings": ["check"],
        "refusals": ["denied"],
        "lead": "chair",
        "max_rounds": 10,
        "visibility": "shared",
        "approval": "strict",
    }
    assert edits.keys() == plan.Plan.model_fields.keys()
    for field, value in edits.items():
        changed = plan.Plan.model_validate({**p.dump(), field: value})
        assert changed != p, field
        with pytest.raises(plan.PlanError):
            service.start(changed, inputs, shown, lambda _, field=field: pytest.fail(field))
    assert store.run_ids(project.root) == []


def test_isolated_route_does_not_inherit_project_provider_override(project, monkeypatch):
    from test_delphi import DELPHI, enforced

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(project.home))
    monkeypatch.setenv("CLAUDE_CODE_USE_BEDROCK", "1")
    project.write(".claude/settings.json", '{"env":{"CLAUDE_CODE_USE_BEDROCK":"0"}}')
    spec = contract.parse(DELPHI + "providers: [anthropic]\n")
    checked, _ = plan.bind(project.root, "isolated", spec, [], goal="estimate", preflight=enforced)
    assert "amazon" in checked.seat("secret").companies
    assert not checked.refusals


def test_fixed_route_rechecked_in_launch_directory(project, monkeypatch):
    from test_delphi import DELPHI, build
    from test_runner import Responses

    from comitia import records, runner

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(project.home))
    monkeypatch.setenv("CLAUDE_CODE_USE_BEDROCK", "0")
    run = build(project, DELPHI + "providers: [anthropic]\n")
    monkeypatch.setenv("CLAUDE_CODE_USE_BEDROCK", "1")
    script = Responses("1", "2", "3", "1", "2", "3")
    result = runner.execute(run, ask=script)
    assert result["status"] == "done" and len(script.prompts) == 6
    for call in records.Ledger(run).data["calls"].values():
        assert "amazon" in call["sessions"][0]["route"]["companies"]
    assert "secret" not in str(result)
    assert "Amazon" in str(runner.report(run)["diagnostics"])


def test_custom_route_unknown_at_launch_and_on_resume(project, monkeypatch):
    from test_runner import Responses, prepare

    from comitia import records, runner, service

    run = prepare(project, DIRECT)
    run.update_state(status="stopped")

    def unknown(*args, **kwargs):
        raise plan.api.RouteError("not a public provider")

    monkeypatch.setattr(plan.api, "route", unknown)
    service.resume(run, lambda _: "direct")
    assert runner.execute(run, ask=Responses("yes"))["status"] == "done"
    call = records.Ledger(run).data["calls"]["response-reader"]
    assert call["sessions"][0]["route"]["companies"] == []
    assert "Provider unknown" in str(runner.report(run)["diagnostics"])


def test_unknown_at_check_allows_known_provider_at_start(project, monkeypatch):
    from comitia import service

    def unknown(*args, **kwargs):
        raise plan.api.RouteError("private value")

    with monkeypatch.context() as patch:
        patch.setattr(plan.api, "route", unknown)
        p, i = project.plan()
        service.present(p, i, lambda _: None)
        assert not p.companies and "private value" not in str(p.warnings)
    fresh, _ = project.plan()
    assert fresh.companies and plan.checked_plan(fresh, p.plan_id).dump() == p.dump()
    assert plan.checked_plan(fresh, "../bad") is None


def test_preflight_io_error_is_a_seat_refusal(project):
    def broken(request):
        raise OSError("temporary volume full")

    p, _ = plan.bind(
        project.root, "sample", contract.parse(DIRECT), [], goal="Review", preflight=broken
    )
    assert any("reader: claude" in item and "temporary volume full" in item for item in p.refusals)


def test_finding_and_post_credit_the_actual_provider_family(project, monkeypatch):
    from test_claims import CLAIM, REVIEW
    from test_runner import Responses, prepare

    from comitia import findings, posting, runner

    run = prepare(project, REVIEW + "reuse_inputs: [claims]\n")
    monkeypatch.setattr(
        plan.api, "route", lambda *_, **__: plan.api.Route("google", ("google",), "test")
    )
    assert runner.execute(run, ask=Responses(CLAIM))["status"] == "done"
    assert findings.load(run).get("F1").families == ["google"]
    body = posting.compose(project.root, run, local=True).body
    assert "Google" in body and "Anthropic" not in body
    from test_groups import GROUP
    from test_synthesis import reply

    child = prepare(project, GROUP, goal=None, source=run.id)
    assert runner.execute(child, ask=Responses())["status"] == "waiting"
    reply(child, {"views": [{"members": ["F1"], "severity": "blocker"}], "view": "ok"})
    assert runner.execute(child, ask=Responses())["status"] == "done"
    assert "reader · Google" in posting.compose(project.root, child, local=True).body


def test_upgrade_after_check_preserves_shown_id(project):
    from comitia import service

    checked, inputs = project.plan()
    service.present(checked, inputs, lambda _: None)
    fresh = checked.model_copy(deep=True)
    fresh.seats[0].version = "2.0"
    fresh.plan_id = plan._hash(fresh)
    assert plan.checked_plan(fresh, checked.plan_id).dump() == checked.dump()
