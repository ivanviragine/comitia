"""Old inputs are refused, including all launch and mutation paths."""

import pytest
from typer.testing import CliRunner

from comitia import api, commands, contract, control, plan, runner, service, store


@pytest.mark.parametrize("command", ["panel", "converse", "import-journal"])
def test_retired_commands(project, command):
    assert CliRunner().invoke(commands.app, [command, "anything"]).exit_code != 0
    assert not hasattr(api, command)
    assert not store.run_ids(project.root)


@pytest.mark.parametrize(
    "action",
    [runner.report, control.stop, lambda r: service.resume(r, lambda p: "user"), service.execute],
)
def test_historical_run_is_read_only(project, action):
    folder = store.create_run(project.root)
    store.write_json(folder.plan, {"version": 1})
    folder.update_state(status="starting")

    def snapshot():
        return {p: p.read_bytes() for p in folder.path.rglob("*") if p.is_file()}

    before = snapshot()
    with pytest.raises(plan.PlanError, match=r"Historical|Approval required"):
        action(folder)
    assert snapshot() == before


def test_v1_input():
    with pytest.raises(ValueError):
        contract.parse("format: answers\nparticipants: [{id: critic, tool: claude}]")


def test_historical_browser_detail_reports_permanent_format_error(project):
    from comitia.web.service import ApiError, Service

    folder = store.create_run(project.root)
    store.write_json(folder.plan, {"version": 1})
    folder.update_state(status="done")
    with pytest.raises(ApiError, match="Unsupported run format") as exc:
        Service(project.root, can_approve=False).run(str(folder.id))
    assert exc.value.status == 410
    assert not (folder.path / "records.json").exists()


def test_historical_annotation_reports_unsupported_format(project):
    folder = store.create_run(project.root)
    store.write_json(folder.plan, {"version": 1})
    folder.update_state(status="done")
    result = CliRunner().invoke(commands.app, ["note", "F1", "--text", "testing"])
    assert result.exit_code != 0 and "Unsupported run format" in result.output
