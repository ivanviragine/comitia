import json

import pytest
from crossby import api
from test_claims import REVIEW
from test_routing import PANEL
from test_runner import ByRole, Responses, prepare

from comitia import records, runner


def structured(*answers):
    def ask(request, cancel):
        ask.schemas.append(request.response_schema)
        ask.prompts.append(request.prompt)
        return Responses("unused")(request, cancel).model_copy(
            update={"output": api.JsonOutput(value=next(items))}
        )

    items = iter(answers)
    ask.schemas = []
    ask.prompts = []
    return ask


def test_claims_and_recheck_use_structured_output(project):
    spec = REVIEW.replace("claude", "antigravity-cli")
    path = project.root / "PRD.md"
    ask = structured(
        {"claims": [{"title": "risk", "severity": "advice"}]},
        {"claims": []},
        {"F1": {"verdict": "open", "reason": "unchanged"}},
    )
    first = prepare(project, spec, material=[path])
    assert runner.execute(first, ask=ask)["status"] == "done"
    second = prepare(project, spec, material=[path], prior=first.id)
    assert runner.execute(second, ask=ask)["status"] == "done"
    claims, again, votes = ask.schemas
    assert claims == again and claims["type"] == votes["type"] == "object"
    assert claims["properties"]["claims"]["items"]["required"] == ["title", "severity"]
    assert votes["required"] == ["F1"]


def test_dispatch_schema_and_local_validation(project):
    spec = PANEL.replace("tool: claude, authority", "tool: antigravity-cli, authority")
    ask = structured({"to": ["wrong"], "question": "test"}, {"final": "ok"})
    run = prepare(project, spec)
    assert runner.execute(run, ask=ask)["status"] == "done"
    assert "previous reply failed validation" in ask.prompts[1]
    for prompt in ask.prompts:
        assert "Return raw JSON only" not in prompt
        assert "Return one complete JSON value" not in prompt
        assert '{"final":' not in prompt
    assert ask.schemas[0]["type"] == "object"
    assert ask.schemas[0]["anyOf"][1]["properties"]["to"]["items"]["enum"] == ["a", "b"]
    other = structured([])
    assert runner.execute(prepare(project, REVIEW), ask=other)["status"] == "done"
    assert other.schemas == [None]


CHAIR = """participants:
  logistics: {tool: codex}
lead: {tool: antigravity-cli, authority: decide}
exchange: {type: consultation, max_rounds: 1}
outputs:
  decision: {type: decision, source: lead, primary: true}
  trail: {type: transcript, source: exchange}
"""


def test_native_dispatch_commits_one_closing_answer(project):
    run = prepare(project, CHAIR)
    verdict = '  Use "two" crates.\n23 kg > 20 kg ✓  '
    ask = ByRole(
        lead=structured(
            {"question": "How many crates?", "to": ["logistics"]},
            {"final": json.dumps({"final": verdict})},
        ),
        logistics=Responses("Two"),
    )
    assert runner.execute(run, ask=ask)["status"] == "done"
    calls = records.Ledger(run).data["calls"]
    assert calls["lead-1"]["value"] == {"final": verdict}
    assert calls["lead-1"]["attempts"] == 1
    outputs = runner.report(run)["outputs"]
    assert outputs["decision"]["value"] == outputs["trail"]["value"][-1]["value"] == verdict
    assert json.loads(run.report_json.read_text())["outputs"] == outputs


@pytest.mark.parametrize(
    "answer",
    [
        "ordinary text",
        '{"count": 2}',
        '{"to":["logistics"],"question":"more?"}',
        '{"final":"two","reason":"weight"}',
        '{"final":"yes","final":"no"}',
        '{"final":42}',
        '{"final":"  "}',
        '{"final":"two"',
        'Here is {"final":"two"}',
        '{"final":"two"} {"final":"more"}',
        r'{"final":"\ud800"}',
    ],
)
def test_native_dispatch_preserves_other_text(project, answer):
    run = prepare(project, CHAIR)
    assert runner.execute(run, ask=structured({"final": answer}))["status"] == "done"
    assert runner.report(run)["outputs"]["decision"]["value"] == answer


def test_native_dispatch_decodes_at_most_one_extra_envelope(project):
    run = prepare(project, CHAIR)
    answer = '{"final":"literal"}'
    ask = structured({"final": json.dumps({"final": answer})})
    assert runner.execute(run, ask=ask)["status"] == "done"
    assert runner.report(run)["outputs"]["decision"]["value"] == answer


@pytest.mark.parametrize("backend", ["antigravity-cli", "codex"])
def test_text_dispatch_preserves_literal_envelope(project, backend):
    run = prepare(project, CHAIR.replace("antigravity-cli", backend))
    answer = '{"final":"literal"}'
    assert runner.execute(run, ask=Responses(json.dumps({"final": answer})))["status"] == "done"
    assert runner.report(run)["outputs"]["decision"]["value"] == answer


def test_fresh_claims_require_explicit_matches_before_reopening(project):
    from comitia import findings

    spec = REVIEW.replace("claude", "antigravity-cli")
    path = project.root / "PRD.md"
    first = prepare(project, spec, material=[path])
    initial = structured({"claims": [{"title": "Original risk", "severity": "blocker"}]})
    assert runner.execute(first, ask=initial)["status"] == "done"
    findings.dismiss(first, "F1", "intentional")
    second = prepare(project, spec, material=[path], prior=first.id)
    vote = {"verdict": "open", "reason": "still present"}
    ask = structured(
        {"claims": [{"title": "Reworded risk", "severity": "blocker"}]},
        {"F1": vote},
        {"F1": {**vote, "matches": [1]}},
    )
    assert runner.execute(second, ask=ask)["status"] == "done"
    assert "matches" in ask.schemas[1]["properties"]["F1"]["required"]
    assert "previous reply failed validation" in ask.prompts[2]
    [issue] = findings.load(second).findings
    assert issue.id == "F1" and issue.status == "dismissed" and issue.objections
