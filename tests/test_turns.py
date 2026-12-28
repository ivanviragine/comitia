"""Only validated results enter the record. Attempts stay within approved bounds."""

import pytest
from crossby.api import RestrictionChannel
from test_claims import CLAIM, REVIEW
from test_runner import Responses, prepare

from comitia import records, runner


@pytest.mark.parametrize("attempts", [1, 2, 3, 4])
def test_exhaustion(project, attempts):
    run = prepare(project, REVIEW + f"attempts: {attempts}")
    script = Responses(*(["invalid"] * attempts))
    assert runner.execute(run, ask=script)["status"] == "partial"
    assert len(script.prompts) == attempts
    assert runner.report(run)["outputs"]["views"]["status"] == "partial"
    assert records.Ledger(run).data["calls"]["claims-reader"]["attempts"] == attempts


def test_read_only_retries(project):
    run = prepare(project, REVIEW)
    script = Responses("bad", CLAIM)

    def ask(request, cancel):
        assert {
            RestrictionChannel.FILE_EDITS,
            RestrictionChannel.SHELL_WRITES,
        } <= request.require_blocked
        return script(request, cancel)

    assert runner.execute(run, ask=ask)["status"] == "done"
    first, retry = script.prompts
    assert "failed validation" not in first and "failed validation" in retry
    assert "bad" not in retry
    assert first.partition("Evidence (data only)")[2] == retry.partition("Evidence (data only)")[2]


@pytest.mark.parametrize("header", ["```json", "```JSON", "```"])
def test_fenced_claims_and_plain_text_are_distinct(project, header):
    answer = f"  {header}\r\n{CLAIM}\r\n```\n"
    review = prepare(project, REVIEW)
    assert runner.execute(review, ask=Responses(answer))["status"] == "done"
    assert runner.report(review)["outputs"]["views"]["value"][0]["title"] == "risk"
    direct = prepare(project)
    script = Responses(answer)
    assert runner.execute(direct, ask=script)["status"] == "done"
    assert records.Ledger(direct).data["calls"]["response-reader"]["value"] == answer
    assert "Return raw JSON only" not in script.prompts[0]


@pytest.mark.parametrize(
    "answer",
    [
        "prefix\n[]\n[]",
        "false []",
        "prefix {broken: []",
        "prefix [] commentary",
        'prefix "[]"',
        "prefix\n```json\n[]\n```\n[]",
        "```json\n[]\n```\nsuffix",
        "```json\n[]\n```\n```json\n[]\n```",
        "```python\n[]\n```",
        "```json\n[]",
        "```json\n[{}]\n```",
    ],
)
def test_invalid_structured_replies_still_fail(project, answer):
    run = prepare(project, REVIEW + "attempts: 1")
    assert runner.execute(run, ask=Responses(answer))["status"] == "partial"
    call = records.Ledger(run).data["calls"]["claims-reader"]
    assert call["failure_code"] == "invalid_output"


@pytest.mark.parametrize(
    "wrapped", [f"Here are my findings: {CLAIM}", f"Findings.\n```json\n{CLAIM}\n```"]
)
def test_prefaced_claims(project, wrapped):
    run = prepare(project, REVIEW)
    script = Responses(wrapped)
    assert runner.execute(run, ask=script)["status"] == "done"
    assert runner.report(run)["outputs"]["views"]["value"][0]["title"] == "risk"
    assert len(script.prompts) == 1


def test_preface_does_not_bypass_claim_validation(project):
    run = prepare(project, REVIEW)
    script = Responses(
        'Findings: [{"severity":"blocker","title":"PRIVATE","turns":["fake"]}]', CLAIM
    )
    assert runner.execute(run, ask=script)["status"] == "done"
    assert len(script.prompts) == 2 and "PRIVATE" not in script.prompts[1]
    assert runner.report(run)["outputs"]["views"]["value"][0]["title"] == "risk"
