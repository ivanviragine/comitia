from test_binding import DIRECT
from test_runner import Responses, prepare
from typer.testing import CliRunner

from comitia import commands, control, runner, web


def test_progress_during_human_wait(project):
    run = prepare(project, DIRECT.replace("exchange:", "  peer: {human: true}\nexchange:"))
    assert runner.execute(run, ask=Responses("PRIVATE"))["status"] == "waiting"
    result = CliRunner().invoke(commands.app, ["status", str(run.id)])
    assert result.exit_code == 0
    assert "response · committed" not in result.output
    assert "Role peer · response" in result.output
    private = CliRunner().invoke(commands.app, ["status", str(run.id), "--json"])
    assert '"seats": []' in private.stdout and "PRIVATE" not in private.stdout
    # Public clients hide seat activity while a human has the terminal.
    assert web.Service(project.root, can_approve=False).run(str(run.id))["seats"] == []
    seats = control.progress(run)
    assert seats[0]["seconds"] >= 0 and seats[1]["seconds"] is None
    assert "PRIVATE" not in str(seats)
