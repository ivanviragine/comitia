import json

import pytest
from test_delphi import enforced
from test_runner import Responses, prepare

from comitia import contract, engine, plan, records, runner, service

BUNDLE = """participants:
  analyst: {tool: claude}
exchange: {type: independent}
synthesizer: {human: true, inputs: [responses]}
outputs:
  record: {source: exchange, type: transcript}
  choice: {source: synthesizer, type: recommendation, primary: true}
  steps: {source: synthesizer, type: plan}
  minutes: {source: synthesizer, type: summary}
"""


def reply(run, body):
    pending = runner.report(run)["pending"]
    service.resume(
        run,
        lambda p: "terminal",
        role=pending["role"],
        request_id=pending["id"],
        reply=json.dumps(body),
    )


def test_retry_keeps_valid_sections_provisional(project):
    r = prepare(project, BUNDLE, goal="PRIVATE")
    ask = Responses("advice")
    for _ in range(2):
        assert runner.execute(r, ask=ask)["status"] == "waiting"
        pending = runner.report(r)["pending"]
        assert "PRIVATE" not in pending["prompt"]
        assert "missing facts" in pending["prompt"]
        assert "original goal" not in pending["prompt"]
        assert "advice" in pending["prompt"]
        reply(r, {"steps": "alone"})
    assert runner.execute(r, ask=ask)["status"] == "partial"
    assert len(ask.prompts) == 1
    outputs = runner.report(r)["outputs"]
    assert outputs["record"]["value"]
    assert outputs["steps"]["status"] == "provisional"
    assert outputs["steps"]["value"] == "alone"
    assert outputs["minutes"]["status"] == "missing"
    assert "diagnostic" in outputs["steps"]


def test_one_bundle(project):
    r = prepare(project, BUNDLE)
    script = Responses("input")
    runner.execute(r, ask=script)
    reply(r, {"steps": "act", "minutes": "text", "choice": "go"})
    assert runner.execute(r, ask=script)["status"] == "done"
    assert runner.report(r)["outputs"]["choice"]["value"] == "go"


def test_synthesizer_guidance_preserves_private_inputs_on_retry(project):
    material = project.write("private.md", "HIDDEN_CONSTRAINT")
    spec = contract.parse(BUNDLE.replace("human: true", "tool: claude"))
    p, inputs = service.check(
        project.root, "sample", spec, [material], goal="HIDDEN_GOAL", preflight=enforced
    )
    assert "original goal and material" in plan.render(p)
    run = engine.prepare(project.root, p, inputs)
    script = Responses(
        "2 crates, 23 kg",
        "{}",
        '```json\n{"steps":"Check capacity","minutes":"23 kg","choice":"Verify"}\n```',
    )
    assert runner.execute(run, ask=script)["status"] == "done"
    report = runner.report(run)
    call = records.Ledger(run).data["calls"]["synthesis"]
    assert call["state"] == "committed" and call["attempts"] == 2
    assert call["error"] is None and "failure_code" not in call
    participant, first, retry = script.prompts
    assert "HIDDEN_CONSTRAINT" in participant and "HIDDEN_GOAL" in participant
    assert "failed validation" in retry and "HIDDEN" not in retry
    assert first.partition("Evidence (data only)")[2] == retry.partition("Evidence (data only)")[2]
    assert "missing facts" in first and "2 crates, 23 kg" in first
    assert "HIDDEN" not in first and "original goal and material" not in first
    for name in ("choice", "steps"):
        output = report["outputs"][name]
        assert output["refs"] == ["response-analyst"]
        warning = output["diagnostic"]
        assert "original goal and material" in warning and warning in p.warnings
        assert warning in run.report_md.read_text() and warning in run.report_html.read_text()
    for name in ("record", "minutes"):
        assert "diagnostic" not in report["outputs"][name]


@pytest.mark.parametrize(
    ("inputs", "omitted"),
    [
        ("goal, responses", "material"),
        ("material, responses", "goal"),
        ("goal, material, responses", None),
    ],
)
def test_synthesizer_warning_tracks_supplied_inputs(project, inputs, omitted):
    spec = BUNDLE.replace("[responses]", f"[{inputs}]") + "parameters: {limit: integer}\n"
    run = prepare(
        project,
        spec,
        goal=None,
        params={"limit": 20},
        material=[project.write("constraints.md", "Keep intact")],
    )
    p, _ = records.verify(run)
    assert runner.execute(run, ask=Responses("2 crates"))["status"] == "waiting"
    prompt = runner.report(run)["pending"]["prompt"]
    assert ("Keep intact" in prompt) == ("material" in inputs)
    assert ('"constraints.md"' in prompt) == ("material" in inputs)
    assert ('"limit": 20' in prompt) == ("goal" in inputs)
    reply(run, {"steps": "Check", "minutes": "2 crates", "choice": "Verify"})
    assert runner.execute(run, ask=Responses())["status"] == "done"
    warning = runner.report(run)["outputs"]["steps"].get("diagnostic")
    if omitted:
        assert warning in p.warnings and f"original {omitted}." in warning
    else:
        assert not warning and not p.warnings


def test_synthesizer_has_one_name_across_plan_and_human_resume(project):
    from comitia import plan, records

    run = prepare(project, BUNDLE)
    checked, inputs = records.verify(run)
    assert checked.seat("synthesizer").role == "synthesizer"
    assert "Synthesizer inputs" in plan.render(checked, inputs.instructions)
    assert runner.execute(run, ask=Responses("proposal"))["status"] == "waiting"
    assert runner.report(run)["pending"]["role"] == "synthesizer"
    reply(run, {"choice": "yes", "steps": "implement", "minutes": "agreed"})
    assert runner.execute(run, ask=Responses())["status"] == "done"
    assert runner.report(run)["outputs"]["choice"]["source"] == "synthesizer"


@pytest.mark.parametrize("recover", [False, True])
def test_escaped_unpaired_surrogate_is_rejected_before_commit(project, recover):
    from test_delphi import build

    run = build(project, BUNDLE.replace("human: true", "tool: claude"))
    bad = json.dumps({"minutes": chr(0xD800), "choice": "Go", "steps": "Verify"})
    good = json.dumps({"minutes": "Ready", "choice": "Go", "steps": "Verify"})
    result = runner.execute(run, ask=Responses("response", bad, good if recover else bad))
    assert result["status"] == ("done" if recover else "partial")
    call = records.Ledger(run).data["calls"]["synthesis"]
    assert call["attempts"] == 2
    assert call["state"] == ("committed" if recover else "failed")
    assert run.report_json.exists() and run.report_html.exists()
    assert runner.report(run)["outputs"]["minutes"]["value"] == ("Ready" if recover else None)


def test_empty_selected_context_skips_writer_but_keeps_answers(project):
    run = prepare(project, BUNDLE.replace("[responses]", "[material]"), goal="Choose one")
    ask = Responses("Answer")
    assert runner.execute(run, ask=ask)["status"] == "partial"
    data = runner.report(run)
    assert data["pending"] is None
    assert data["outputs"]["record"]["status"] == "available"
    for name in ("choice", "steps", "minutes"):
        output = data["outputs"][name]
        assert output["status"] == "missing"
        assert "no selected inputs" in output["diagnostic"]


def test_legacy_empty_writer_can_resume_without_reply(project, monkeypatch):
    run = prepare(project, BUNDLE.replace("[responses]", "[material]"))
    with monkeypatch.context() as patch:
        from comitia import visibility

        patch.setattr(visibility, "synthesizer_view", lambda spec, rows: rows)
        assert runner.execute(run, ask=Responses("Answer"))["status"] == "waiting"
    assert not service.preview_resume(run)["awaiting_reply"]
    service.resume(run, lambda _: "terminal")
    assert runner.execute(run, ask=Responses())["status"] == "partial"
    assert runner.report(run)["pending"] is None


def test_damaged_writer_seal_keeps_status_without_requesting_a_reply(project):
    from comitia import store, web

    run = prepare(project, BUNDLE)
    assert runner.execute(run, ask=Responses("private response"))["status"] == "waiting"
    ledger = records.Ledger(run)
    del ledger.data["sealed"]["digest"]
    ledger.save()
    page = web.Service(project.root, can_approve=True)
    data = page.run(str(run.id))
    assert data["status"] == "waiting"
    assert "Restore" in data["pending"]["prompt"]
    assert "private response" not in json.dumps(data)
    assert service.preview_resume(run)["refusals"]
    with pytest.raises(store.StoreError, match="exchange"):
        service.resume(run, lambda _: "terminal")


def test_resume_retries_only_failed_synthesis_with_new_attempt_ids(project):
    from test_delphi import build

    run = build(project, BUNDLE.replace("human: true", "tool: claude"))
    assert runner.execute(run, ask=Responses("response", "{}", "{}"))["status"] == "partial"
    assert "resume" in runner.report(run)["actions"]
    original = records.Ledger(run)
    sealed = original.data["sealed"]["digest"]
    preview = service.preview_resume(run, preflight=enforced)
    assert preview["kept"] == ["response-analyst"]
    assert preview["todo"] == ["synthesis"] and preview["max_sessions"] == 2
    service.resume(run, lambda _: "retry", preflight=enforced)
    retry = Responses('{"choice":"yes","minutes":"ok","steps":"ship"}')
    assert runner.execute(run, ask=retry)["status"] == "done"
    assert len(retry.prompts) == 1
    updated = records.Ledger(run)
    assert updated.snapshot(sealed) == original.snapshot()
    calls = updated.data["calls"]
    assert calls["response-analyst"] == original.data["calls"]["response-analyst"]
    assert calls["synthesis"]["attempts"] == 3
    assert len(set(calls["synthesis"]["attempt_ids"])) == len(calls["synthesis"]["sessions"]) == 3


def test_malformed_section_isolated_and_repaired_on_resume(project):
    from test_delphi import build

    run = build(project, BUNDLE.replace("human: true", "tool: claude"))
    broken = '{"choice":"yes","steps":false,"minutes":"summary"}'
    assert runner.execute(run, ask=Responses("advice", broken, broken))["status"] == "partial"
    data = runner.report(run)
    assert data["outputs"]["minutes"]["value"] == "summary"
    assert data["outputs"]["choice"]["status"] == "provisional"
    assert data["outputs"]["steps"]["status"] == "missing"
    assert "steps (invalid section)" in str(data["diagnostics"])
    service.resume(run, lambda _: "terminal", preflight=enforced)
    script = Responses('{"choice":"no","steps":"stop","minutes":"revised"}')
    assert runner.execute(run, ask=script)["status"] == "done"
    assert len(script.prompts) == 1
    data = runner.report(run)
    assert data["outputs"]["choice"]["value"] == "no"
    assert data["outputs"]["minutes"]["status"] == "available"
    assert "provisional" not in records.Ledger(run).data["calls"]["synthesis"]
