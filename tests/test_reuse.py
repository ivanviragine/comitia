import pytest
from conftest import fake_preflight
from test_binding import DIRECT
from test_routing import PANEL
from test_runner import ByRole, Responses, prepare
from test_synthesis import reply

from comitia import contract, control, engine, plan, records, runner, service

MINUTES = """participants:
  critic: {tool: claude}
exchange: {type: independent}
synthesizer: {human: true, inputs: [responses]}
outputs:
  minutes: {type: summary, source: synthesizer}
"""


def test_reuse(project):
    r = prepare(project)
    runner.execute(r, ask=Responses("original"))
    assert runner.report(r)["actions"] == ["report", "reuse"]
    spec = contract.parse(MINUTES)
    p, i = service.check(project.root, "second", spec, [], source=r.id)
    assert not p.warnings
    assert p.max_sessions == 0 and len(p.seats) == 1
    child = engine.prepare(project.root, p, i)
    assert runner.execute(child, ask=Responses())["status"] == "waiting"
    assert runner.report(child)["actions"] == ["report", "resume"]
    assert "original" in runner.report(child)["pending"]["prompt"]
    reply(child, {"minutes": "account"})
    assert runner.execute(child, ask=Responses())["status"] == "done"
    assert runner.report(child)["actions"] == ["report"]
    assert records.Ledger(r).snapshot(p.source_digest)
    with pytest.raises(plan.PlanError, match="parameters"):
        service.check(
            project.root,
            "new",
            spec.model_copy(update={"parameters": {"x": "string"}}),
            [],
            source=r.id,
            params={"x": "change"},
        )
    with pytest.raises(plan.PlanError):
        service.check(
            project.root,
            "second",
            contract.parse(contract.render(spec).replace("responses", "material")),
            [],
            source=r.id,
        )


def test_saved_advice_warns_without_expanding_access(project):
    original = prepare(project, goal=None, material=[project.write("limits.md", "PRIVATE")])
    runner.execute(original, ask=Responses("2 crates, 23 kg"))
    advice = MINUTES.replace("type: summary", "type: plan")
    child = prepare(project, advice, goal=None, source=original.id)
    p, _ = records.verify(child)
    assert "original material" in plan.render(p)
    assert runner.execute(child, ask=Responses())["status"] == "waiting"
    prompt = runner.report(child)["pending"]["prompt"]
    assert "2 crates, 23 kg" in prompt and "missing facts" in prompt
    assert "PRIVATE" not in prompt and "original material" not in prompt
    reply(child, {"minutes": "Check per-crate constraints first"})
    assert runner.execute(child, ask=Responses())["status"] == "done"
    out = runner.report(child)["outputs"]["minutes"]
    assert out["refs"] == ["response-reader"]
    assert out["diagnostic"] in p.warnings
    with pytest.raises(plan.PlanError, match="did not authorize"):
        prepare(
            project,
            advice.replace("[responses]", "[material, responses]"),
            goal=None,
            source=original.id,
        )


def test_reuse_preserves_source_restrictions(project):
    run = prepare(project, DIRECT + "approval: strict\nrequire_blocked: [web]\n")
    runner.execute(run, ask=Responses("protected"))
    child = contract.parse("""participants:
  reader: {tool: claude}
exchange: {type: independent}
synthesizer: {tool: claude, inputs: [responses]}
approval: none
require_blocked: [hooks]
outputs:
  minutes: {type: summary, source: synthesizer}
""")
    probes = []

    def preflight(request):
        probes.append({channel.value for channel in request.require_blocked})
        return fake_preflight(request)

    p, _ = service.check(project.root, "child", child, [], source=run.id, preflight=preflight)
    assert p.approval == "strict"
    assert {"web", "hooks"} <= set(p.require_blocked)
    assert probes == [set(p.require_blocked)]
    assert not p.refusals


def test_private_panel_synthesizer(project):
    r = prepare(
        project,
        PANEL.replace(
            "outputs:",
            "synthesizer: {human: true, inputs: [goal, shared_turns]}\n"
            "outputs:\n  minutes: {type: summary, source: synthesizer, primary: true}",
        ),
    )
    script = Responses('{"question":"example","to":["a"]}', "SECRET", '{"final":"ok"}')
    for _ in range(2):
        assert runner.execute(r, ask=script)["status"] == "waiting"
        assert "SECRET" not in runner.report(r)["pending"]["prompt"]
        reply(r, {})

    runner.execute(r, ask=script)
    spec = records.verify(r)[0].spec
    with pytest.raises(plan.PlanError, match="blind human"):
        service.check(
            project.root,
            "new",
            spec.model_copy(
                update={
                    "outputs": {"minutes": spec.outputs["minutes"]},
                    "synthesizer": spec.synthesizer.model_copy(
                        update={"inputs": ("shared_turns",)}
                    ),
                }
            ),
            [],
            source=r.id,
        )


def test_empty_exchange_cannot_be_reused(project):
    first = prepare(project)
    assert runner.execute(first, ask=Responses("", ""))["status"] == "partial"
    assert "reuse" not in runner.report(first)["actions"]
    assert not control.list_runs(project.root)[0]["reusable"]
    with pytest.raises(plan.PlanError, match="no completed contributions"):
        prepare(project, MINUTES, goal=None, source=first.id)


def test_no_visible_source_evidence(project):
    first = prepare(project)
    runner.execute(first, ask=Responses("answer"))
    with pytest.raises(plan.PlanError, match="no evidence visible"):
        prepare(project, MINUTES.replace("responses", "verdict"), goal=None, source=first.id)


def test_partial_exchange_cannot_become_complete_by_rewriting(project):
    first = prepare(project, DIRECT.replace("exchange:", "  peer: {tool: claude}\nexchange:"))
    assert (
        runner.execute(first, ask=ByRole(reader=Responses("available"), peer=Responses("", "")))[
            "status"
        ]
        == "partial"
    )
    assert control.list_runs(project.root)[0]["reusable"]
    second = prepare(project, MINUTES, goal=None, source=first.id)
    assert "remain partial" in plan.render(records.verify(second)[0])
    runner.execute(second, ask=Responses())
    reply(second, {"minutes": "Summary of the available response"})
    assert runner.execute(second, ask=Responses())["status"] == "partial"
    assert runner.report(second)["failures"] == ["source contributions"]


@pytest.mark.parametrize("visibility", ["private", "shared"])
def test_panel_minutes_warn_owner_only(project, visibility):
    spec = PANEL.replace("private", visibility).replace(
        "outputs:",
        "synthesizer: {human: true, inputs: [goal, shared_turns]}\n"
        "outputs:\n  minutes: {type: summary, source: synthesizer, primary: true}",
    )
    run = prepare(project, spec)
    p, _ = records.verify(run)
    private = visibility == "private"
    assert ("no exchange evidence" in plan.render(p)) == private
    script = Responses('{"question":"example","to":["a"]}', "SECRET", '{"final":"ok"}')
    assert runner.execute(run, ask=script)["status"] == "waiting"
    prompt = runner.report(run)["pending"]["prompt"]
    assert ("SECRET" in prompt) != private and "no exchange evidence" not in prompt
    reply(run, {"minutes": "notes"})
    assert runner.execute(run, ask=script)["status"] == "done"
    out = runner.report(run)["outputs"]["minutes"]
    assert ("no exchange evidence" in out.get("diagnostic", "")) == private
    assert (out["refs"] == ["goal"]) == private


def test_reuse_minutes_checked_against_actual_source(project):
    original = prepare(project, PANEL + "reuse_inputs: [goal, shared_turns]\n")
    runner.execute(
        original, ask=Responses('{"question":"example","to":["a"]}', "SECRET", '{"final":"ok"}')
    )
    spec = MINUTES.replace("[responses]", "[goal, shared_turns]")
    child = prepare(project, spec, source=original.id, goal=None)
    assert "no exchange evidence" in plan.render(records.verify(child)[0])
    runner.execute(child, ask=Responses())
    reply(child, {"minutes": "notes"})
    runner.execute(child, ask=Responses())
    assert "no exchange evidence" in runner.report(child)["outputs"]["minutes"]["diagnostic"]


def test_stopped_source_can_reuse_completed_exchange(project):
    first = prepare(project, DIRECT)
    runner.execute(first, ask=Responses("complete"))
    first.update_state(status="stopped")
    second = prepare(project, MINUTES, goal=None, source=first.id)
    assert runner.execute(second, ask=Responses())["status"] == "waiting"


def test_reuse_worker_rechecks_sealed_source_at_dispatch(project):
    first = prepare(project, DIRECT)
    runner.execute(first, ask=Responses("PRIVATE"))
    second = prepare(project, MINUTES, goal=None, source=first.id)
    source = records.Ledger(first)
    source.data["pending"] = {"id": "new", "reply": "queued"}
    source.save()
    assert runner.execute(second, ask=Responses())["status"] == "failed"
    assert "PRIVATE" not in second.report_md.read_text()


def test_aggregate_reuse_keeps_delphi_isolation(project):
    from test_delphi import DELPHI, build, enforced

    parent = build(project, DELPHI)
    ask = Responses("1", "2", "3", "4", "5", "6")
    assert runner.execute(parent, ask=ask)["status"] == "done"
    writer = MINUTES.replace("human: true", "tool: claude").replace("responses", "aggregate")
    p, _ = service.check(
        project.root, "child", contract.parse(writer), [], source=parent.id, preflight=enforced
    )
    seat = p.seat("synthesizer")
    assert not p.refusals and seat.folder == "own" and not seat.project
