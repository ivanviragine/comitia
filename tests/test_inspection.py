import json

import pytest
from test_claims import REVIEW
from test_routing import PANEL
from test_runner import ByRole, Responses, prepare

from comitia import inspection, runner, web


def test_sources_are_escaped_and_use_the_captured_revision(project):
    path = project.write("source.md", "before")
    run = prepare(project, REVIEW, material=[path])
    claim = json.dumps([{"title": "</summary><script>unsafe</script>", "severity": "advice"}])
    assert runner.execute(run, ask=Responses(claim))["status"] == "done"
    text = run.report_html.read_text()
    assert "<details><summary>F1 · Run 1 · reader · claims-reader" in text
    assert "<script>" not in text and "&lt;script&gt;" in text
    page = web.Service(project.root, can_approve=False)
    path.write_text("after")
    assert page.material("1")["files"] == [{"name": "source.md", "text": "before"}]
    assert page.turn("1", "claims-reader")["value"][0]["severity"] == "advice"


@pytest.mark.parametrize("kind,authority", [("answer", "moderate"), ("decision", "decide")])
def test_published_lead_turn_is_inspectable(project, kind, authority):
    spec = (
        PANEL.replace("moderate", authority)
        .replace("type: transcript, source: exchange", f"type: {kind}, source: lead, primary: true")
        .replace("outputs:", "outputs:\n  issues: {type: findings, source: participants}")
    )
    run = prepare(project, spec)
    script = Responses(
        '{"final":"Ship it"}', '[{"title":"timing","severity":"advice","turns":["lead-0"]}]'
    )
    assert runner.execute(run, ask=script)["status"] == "done"
    page = web.Service(project.root, can_approve=False)
    source = page.turn(str(run.id), "lead-0")
    assert source["value"] == {"final": "Ship it"}
    assert "Turn unavailable" not in run.report_html.read_text()
    assert "lead-0</summary>" in run.report_html.read_text()


def test_withhold_turns_until_complete_and_for_private_replies(project):
    spec = PANEL.replace("type: transcript, source: exchange", "type: decision, source: lead")
    run = prepare(project, spec.replace("moderate", "decide"))
    assert (
        runner.execute(
            run, ask=Responses('{"question":"x","to":["a"]}', "SECRET", '{"final":"done"}')
        )["status"]
        == "done"
    )
    assert "SECRET" not in run.report_html.read_text()
    page = web.Service(project.root, can_approve=False)
    with pytest.raises(web.ApiError):
        page.turn(str(run.id), "reply-0-a")
    run.update_state(status="waiting")
    assert inspection.turns(run) == {}
    with pytest.raises(web.ApiError):
        page.material(str(run.id))


def test_completed_delphi_keeps_individual_estimates_private(project):
    from test_delphi import DELPHI, build

    run = build(project, DELPHI)
    assert (
        runner.execute(run, ask=Responses("12345", "1", "2", "12345", "1", "2"))["status"] == "done"
    )
    page = web.Service(project.root, can_approve=False)
    assert inspection.turns(run) == {}
    with pytest.raises(web.ApiError) as withheld:
        page.turn(str(run.id), "estimate-1-secret")
    assert withheld.value.status == 404
    assert "12345" not in run.report_html.read_text()


@pytest.mark.parametrize("damaged", ["plan.json", "records.json"])
def test_saved_html_reads_each_citation_from_its_own_run(project, damaged):
    path = project.root / "PRD.md"
    first = prepare(project, REVIEW, material=[path])
    claim = '[{"title":"Original risk","severity":"advice"}]'
    assert runner.execute(first, ask=Responses(claim))["status"] == "done"
    second = prepare(project, REVIEW, material=[path], prior=first.id)

    def ask(request, cancel):
        answer = (
            '{"F1":{"verdict":"open","reason":"still here"}}'
            if "· recheck" in request.prompt
            else "[]"
        )
        return Responses(answer)(request, cancel)

    assert runner.execute(second, ask=ask)["status"] == "done"
    text = second.report_html.read_text()
    assert f"Run {first.id} · reader · claims-reader</summary>" in text
    assert f"Run {second.id} · reader · judge-reader</summary>" in text
    assert "Turn unavailable" not in text

    broken = first.path / damaged
    broken.write_text("null")
    third = prepare(project, REVIEW, material=[path], prior=second.id)
    assert runner.execute(third, ask=ask)["status"] == "done"
    text = third.report_html.read_text()
    assert "claims-reader</summary><pre>Turn unavailable" in text
    assert "judge-reader</summary><pre>{" in text
    page = web.Service(project.root, can_approve=False)
    with pytest.raises(web.ApiError) as unavailable:
        page.turn(str(first.id), "claims-reader")
    assert unavailable.value.status in {404, 409}
    assert page.turn(str(third.id), "judge-reader")["value"]["F1"]["text"] == "still here"
    latest, previous, original = page.runs()["runs"]
    assert latest["run"] == third.id and latest["status"] == previous["status"] == "done"
    assert page.compare(str(second.id), str(third.id))["related"]
    if damaged == "plan.json":
        assert original["run"] == first.id and original["status"] == "unavailable"
        assert not original["reusable"] and original["counts"] is None
    assert broken.read_text() == "null"


@pytest.mark.parametrize(
    "damaged", [{"text": "\ud800"}, {"reason": "Trimmed"}, {"text": 42}, {"text": "  "}, None]
)
def test_corrupt_revision_withholds_only_the_damaged_turn(project, damaged):
    from test_drafts import CHANGE, DRAFT

    spec = DRAFT.replace("type: critique", "type: critique, visibility: shared")
    spec += "  issues: {type: findings, source: participants, primary: true}\n"
    run = prepare(project, spec, material=[project.root / "PRD.md"])
    claim = '[{"title":"Risk","severity":"advice","turns":["v1"]}]'
    script = ByRole(reader=Responses("comment", "[]"), editor=Responses(json.dumps(CHANGE), claim))
    assert runner.execute(run, ask=script)["status"] == "done"
    report = runner.report(run)
    path = run.path / "records.json"
    data = json.loads(path.read_text())
    data["calls"]["v1"]["value"] = damaged
    path.write_text(json.dumps(data))

    html = inspection.source_html(run, report)
    assert "v1</summary><pre>Turn unavailable" in html
    assert "claims-editor</summary><pre>[" in html
    page = web.Service(project.root, can_approve=False)
    with pytest.raises(web.ApiError) as unavailable:
        page.turn(str(run.id), "v1")
    assert unavailable.value.status == 404
    assert page.turn(str(run.id), "claims-editor")["value"][0]["title"] == "Risk"


def test_private_verdict_does_not_export_unused_text(project):
    spec = PANEL.replace(
        "type: transcript, source: exchange", "type: findings, source: participants"
    )
    path = project.root / "PRD.md"
    first = prepare(project, spec, material=[path])
    answer = '{"final":"Ready"}'
    claims = '[{"title":"missing test","severity":"blocker","turns":["lead-0"]}]'
    assert runner.execute(first, ask=Responses(answer, claims))["status"] == "done"
    second = prepare(project, spec, material=[path], prior=first.id)
    verdict = '{"F1":{"verdict":"open","reason":"still broken","text":"PRIVATE NOTE"}}'
    assert runner.execute(second, ask=Responses(answer, verdict, "[]"))["status"] == "done"
    page = web.Service(project.root, can_approve=False)
    turn = page.turn(str(second.id), "judge-lead")
    for text in [json.dumps(turn), second.report_html.read_text()]:
        assert "still broken" in text and "PRIVATE NOTE" not in text


@pytest.mark.parametrize("visibility", ["private", "shared"])
def test_published_artifact_omits_unpublished_revision_reason(project, visibility):
    from test_drafts import CHANGE, DRAFT

    spec = (
        DRAFT.replace("type: critique", f"type: critique, visibility: {visibility}").replace(
            "type: artifact", "primary: true, type: artifact"
        )
        + "  issues: {type: findings, source: participants}\n"
    )
    run = prepare(project, spec, material=[project.root / "PRD.md"])
    first = json.dumps({**CHANGE, "reason": "PRIVATE REASON", "stop": False})
    last = json.dumps({**CHANGE, "base": "v1", "text": "Final", "reason": "PRIVATE REASON"})
    claims = '[{"title":"Risk","severity":"advice","turns":["v1","v2"]}]'
    script = ByRole(
        reader=Responses("comment", "again", "[]"), editor=Responses(first, last, claims)
    )
    assert runner.execute(run, ask=script)["status"] == "done"
    page = web.Service(project.root, can_approve=False)
    text = run.report_html.read_text()
    assert page.turn(str(run.id), "v2")["value"] == "Final"
    assert "v2</summary><pre>Final</pre>" in text and "PRIVATE REASON" not in text
    if visibility == "shared":
        assert page.turn(str(run.id), "v1")["value"] == "Revised"
        assert "v1</summary><pre>Revised</pre>" in text
    else:
        with pytest.raises(web.ApiError):
            page.turn(str(run.id), "v1")
        assert "v1</summary><pre>Turn unavailable</pre>" in text


@pytest.mark.parametrize("publish", [False, True])
@pytest.mark.parametrize("visibility", ["shared", "private"])
def test_independent_citation_requires_published_response(project, publish, visibility):
    from test_synthesis import reply

    spec = """participants:
  reader: {tool: claude}
exchange: {type: independent}
synthesizer: {human: true, inputs: [responses]}
outputs:
  notes: {type: summary, source: synthesizer}
  issues: {type: findings, source: participants, primary: true}
"""
    spec = spec.replace("type: independent", f"type: independent, visibility: {visibility}")
    if publish:
        spec += "  replies: {type: responses, source: participants}\n"
    run = prepare(project, spec)
    claim = '[{"title":"Risk","severity":"advice","turns":["response-reader"]}]'
    assert runner.execute(run, ask=Responses("PRIVATE DRAFT", claim))["status"] == "waiting"
    reply(run, {"notes": "Summary."})
    assert runner.execute(run, ask=Responses())["status"] == "done"
    page = web.Service(project.root, can_approve=False)
    text = run.report_html.read_text()
    assert ("PRIVATE DRAFT" in text) == publish
    assert "claims-reader" in text
    if publish:
        assert page.turn(str(run.id), "response-reader")["value"] == "PRIVATE DRAFT"
    else:
        with pytest.raises(web.ApiError) as exc:
            page.turn(str(run.id), "response-reader")
        assert exc.value.status == 404


@pytest.mark.parametrize("publish", [False, True])
@pytest.mark.parametrize("visibility", ["private", "shared"])
def test_revision_reason_is_a_separate_transcript_citation(project, publish, visibility):
    from test_drafts import CHANGE, DRAFT

    spec = DRAFT.replace("type: critique", f"type: critique, visibility: {visibility}")
    if publish:
        spec = spec.replace("type: artifact", "type: transcript")
    spec += "  issues: {type: findings, source: participants, primary: true}\n"
    run = prepare(project, spec, material=[project.root / "PRD.md"])
    claim = '[{"title":"Risk","severity":"advice","turns":["reason-v1"]}]'
    script = ByRole(reader=Responses("comment", "[]"), editor=Responses(json.dumps(CHANGE), claim))
    assert runner.execute(run, ask=script)["status"] == "done"
    page = web.Service(project.root, can_approve=False)
    text = run.report_html.read_text()
    assert "reason-v1</summary>" in text
    if publish:
        assert page.turn(str(run.id), "v1")["value"] == CHANGE["text"]
        row = page.turn(str(run.id), "reason-v1")
        assert row["role"] == "editor" and row["value"]["reason"] == CHANGE["reason"]
        assert "Turn unavailable" not in text
    else:
        assert "Turn unavailable" in text and CHANGE["reason"] not in text
        with pytest.raises(web.ApiError):
            page.turn(str(run.id), "reason-v1")


def test_damaged_transcript_row_keeps_other_citations(project):
    from test_drafts import CHANGE, DRAFT

    spec = DRAFT.replace("type: critique", "type: critique, visibility: shared")
    spec = spec.replace("type: artifact", "type: transcript")
    spec += "  issues: {type: findings, source: participants, primary: true}\n"
    run = prepare(project, spec, material=[project.root / "PRD.md"])
    claim = '[{"title":"Risk","severity":"advice","turns":["v1"]}]'
    assert (
        runner.execute(
            run,
            ask=ByRole(
                reader=Responses("comment", "[]"), editor=Responses(json.dumps(CHANGE), claim)
            ),
        )["status"]
        == "done"
    )
    report = runner.report(run)
    path = run.path / "records.json"
    data = json.loads(path.read_text())
    rows = data["outputs"]["draft"]["value"]
    del next(row for row in rows if row["id"] == "v1")["value"]
    path.write_text(json.dumps(data))
    html = inspection.source_html(run, report)
    assert "claims-editor</summary><pre>[" in html
    page = web.Service(project.root, can_approve=False)
    assert page.turn(str(run.id), "claims-editor")["value"][0]["title"] == "Risk"


@pytest.mark.parametrize("damage", ["goal", "truncated", "prior"])
def test_invalid_intermediate_plan_cannot_link_independent_reviews(project, damage):
    material = [project.root / "PRD.md"]
    for _ in range(2):
        run = prepare(project, REVIEW, material=material)
        claim = '[{"title":"Risk","severity":"advice"}]'
        assert runner.execute(run, ask=Responses(claim))["status"] == "done"
    third = prepare(project, REVIEW, material=material, prior=run.id)
    vote = '{"F1":{"verdict":"open","reason":"still present"}}'
    assert runner.execute(third, ask=Responses("[]", vote))["status"] == "done"
    page = web.Service(project.root, can_approve=False)
    assert not page.compare("1", "3")["related"]
    data = json.loads(run.plan.read_text())
    if damage == "goal":
        data["goal"] = chr(0xD800)
    elif damage == "truncated":
        data = {"prior": 1}
    else:
        data["prior"] = 1
    run.plan.write_text(json.dumps(data))
    runs = page.runs()["runs"]
    json.dumps(runs, ensure_ascii=False).encode()
    assert [item["run"] for item in runs] == [3, 2, 1]
    assert runs[0]["status"] == runs[2]["status"] == "done"
    comparison = page.compare("1", "3")
    assert not comparison["related"] and comparison["rows"] == []


def test_prior_citation_keeps_the_original_provisional_turn_after_recovery(project):
    from test_claims import CLAIM

    from comitia import records, service

    path = project.write("source.md", "before")
    spec = REVIEW + "attempts: 1\n"
    parent = prepare(project, spec, material=[path])
    assert runner.execute(parent, ask=Responses(CLAIM[:-1] + ",{}]"))["status"] == "partial"
    child = prepare(project, spec, material=[path], prior=parent.id)
    service.resume(parent, lambda _: "retry")
    revised = Responses(CLAIM.replace("risk", "replacement"))
    assert runner.execute(parent, ask=revised)["status"] == "done"
    check = Responses("[]", '{"F1":{"verdict":"open","reason":"still here"}}')
    assert runner.execute(child, ask=check)["status"] == "done"
    assert "replacement" not in child.report_html.read_text()
    page = web.Service(project.root, can_approve=False)
    cited = page.turn(str(child.id), "claims-reader", str(parent.id))
    assert cited["value"][0]["title"] == "risk"
    assert page.turn(str(parent.id), "claims-reader")["value"][0]["title"] == "replacement"

    archive = records.Ledger(parent)
    archive.data["pending"] = {"id": "new", "reply": "queued"}
    archive.save()
    cited = page.turn(str(child.id), "claims-reader", str(parent.id))
    assert cited["value"][0]["title"] == "risk"
    [entry] = archive.data["history"].values()
    entry["turns"] = None
    archive.save()
    assert "Turn unavailable" in inspection.source_html(child, runner.report(child))
    archive.data.update(history={}, pending=None)
    archive.save()
    with pytest.raises(web.ApiError, match="Turn unavailable"):
        page.turn(str(child.id), "claims-reader", str(parent.id))
