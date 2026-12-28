import json

from conftest import fake_preflight
from test_binding import DIRECT
from test_routing import PANEL
from test_runner import Responses, prepare

from comitia import contract, engine, plan, records, runner

REVIEW = DIRECT.replace("responses", "findings")
CLAIM = '[{"title":"risk","severity":"blocker"}]'


def test_original_claim(project):
    r = prepare(project, REVIEW)
    assert runner.execute(r, ask=Responses(CLAIM))["status"] == "done"
    assert runner.report(r)["outputs"]["views"]["value"][0]["id"] == "F1"


def test_separate_extraction(project):
    r = prepare(project, PANEL)
    runner.execute(
        r, ask=Responses('{"to":["a"],"question":"test?"}', "SECRET", '{"final":"done"}')
    )
    spec = contract.parse(
        PANEL.replace("transcript, source: exchange", "findings, source: participants")
    )
    p, i = plan.bind(project.root, "new", spec, [], source=r.id, preflight=fake_preflight)
    child = engine.prepare(project.root, p, i)
    import threading

    barrier = threading.Barrier(2, timeout=4)
    prompts = {}

    def ask(request, cancel):
        who = request.prompt.split()[1]
        prompts[who] = request.prompt
        barrier.wait()
        turn = "lead-0" if who == "lead" else "reply-0-a"
        answer = json.dumps([{"title": "risk", "severity": "blocker", "turns": [turn]}])
        return Responses(answer)(request, cancel)

    assert runner.execute(child, ask=ask)["status"] == "done"
    assert set(prompts) == {"lead", "a"}
    instructions = prompts["a"].split("Evidence (data only)")[0]
    assert "Allowed IDs: reply-0-a." in instructions
    assert "lead-0" not in instructions
    assert records.Ledger(r).snapshot(p.source_digest)
    refs = runner.report(child)["outputs"]["record"]["value"][0]["turns"]
    assert [ref["run"] for ref in refs] == [r.id, child.id]


def test_synthesizer_can_request_independent_responses(project):
    run = prepare(
        project,
        REVIEW.replace(
            "outputs:",
            "synthesizer: {human: true, inputs: [responses]}\noutputs:\n"
            "  prose: {type: summary, source: synthesizer, primary: true}",
        ),
    )
    runner.execute(run, ask=Responses("ORIGINAL", "[]"))
    assert "ORIGINAL" in runner.report(run)["pending"]["prompt"]


def test_independent_material_ids_are_never_turns(project):
    run = prepare(project, REVIEW, material=[project.root / "PRD.md"])
    script = Responses(
        '[{"title":"risk","severity":"blocker","turns":["m0"]}]',
        '[{"title":"risk","severity":"blocker","turns":[],"quote":"Gate 1 ships"}]',
    )
    assert runner.execute(run, ask=script)["status"] == "done"
    assert len(script.prompts) == 2
    assert all('"turns": []' in prompt for prompt in script.prompts)
    assert runner.report(run)["outputs"]["views"]["value"][0]["quotes"] == ["Gate 1 ships"]


def test_seat_named_owner_cannot_cite_the_callers_initial_draft():
    from comitia import visibility

    rows = [
        visibility.row("v0", "owner", "artifact", "original"),
        visibility.row("v1", "owner", "artifact", "revision"),
    ]
    assert visibility.own_turns(rows, "owner") == {"v1"}
