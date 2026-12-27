from test_binding import DIRECT
from test_runner import Responses, prepare
from typer.testing import CliRunner

from comitia import commands, control, runner, web


def test_progress_during_human_wait(project):
    run = prepare(project, DIRECT.replace("exchange:", "  peer: {human: true}\nexchange:"))
    assert runner.execute(run, ask=Responses("PRIVATE"))["status"] == "waiting"
    result = CliRunner().invoke(commands.app, ["status", str(run.id)])
    assert result.exit_code == 0
    assert "reader" in result.output and "response · committed" in result.output
    assert "peer · human response · response · waiting" in result.output
    # The local owner can inspect progress, a pending human cannot time other seats.
    assert web.Service(project.root, can_approve=False).run(str(run.id))["seats"] == []
    seats = control.progress(run)
    assert seats[0]["seconds"] >= 0 and seats[1]["seconds"] is None
    assert "PRIVATE" not in str(seats)
