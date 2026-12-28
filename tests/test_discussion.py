"""One explicitly authorized lead on both panel schedules."""

import pytest
from test_runner import Responses, prepare
from test_verdict import ONE, VOTE

from comitia import contract, records, runner


@pytest.mark.parametrize("spec", [ONE, VOTE])
def test_member_failure_preserves_closing_answer(project, spec):
    folder = prepare(project, spec)
    script = Responses('{"to":["a"],"question":"risks?"}', "", "", '{"final":"hold"}')
    assert runner.execute(folder, ask=script)["status"] == "partial"
    assert runner.report(folder)["outputs"]["record"]["value"] == "hold"
    assert runner.report(folder)["failures"] == ["reply-0-a"]


@pytest.mark.parametrize("spec", [ONE, VOTE])
def test_stopped_after_dispatch(project, spec):
    folder = prepare(project, spec)

    def ask(cancel):
        cancel.set()
        return '{"to":["a"],"question":"risks?"}'

    script = Responses(ask, "none", '{"final":"ok"}')
    assert runner.execute(folder, ask=script)["status"] == "stopped"
    folder.update_state(status="starting")
    assert runner.execute(folder, ask=script)["status"] == "done"
    assert len(script.prompts) == 3
    assert records.Ledger(folder).snapshot()["records"][-1]["value"] == "ok"


def test_no_implicit_lead():
    with pytest.raises(ValueError, match="explicit lead"):
        contract.parse(
            "\n".join(line for line in VOTE.splitlines() if not line.startswith("lead:"))
        )
