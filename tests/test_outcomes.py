"""Role and phase scripts for black-box comparisons across the runner switch."""

from test_groups import GROUP
from test_runner import ByRole, Responses, prepare
from test_synthesis import reply

from comitia import findings as fd
from comitia import records, runner


def test_independent_inputs_and_failed_synthesizer(project):
    run = prepare(project, GROUP.replace("exchange:", "  peer: {tool: claude}\nexchange:"))
    script = ByRole(
        reader=Responses('[{"title":"PRIVATE-CANARY","severity":"blocker"}]'), peer=Responses("[]")
    )
    assert runner.execute(run, ask=script)["status"] == "waiting"
    assert "PRIVATE-CANARY" not in script.scripts["peer"].prompts[0]
    reply(run, {})
    assert runner.execute(run, ask=script)["status"] == "partial"
    (item,) = fd.load(run).findings
    assert item.title == "PRIVATE-CANARY" and item.severity == "blocker"
    assert records.Ledger(run).data["calls"][item.turns[0].turn]["role"] == "reader"
