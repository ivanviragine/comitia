import pytest
from crossby import api
from test_runner import Responses, prepare

from comitia import records, runner


@pytest.mark.parametrize("recover", [True, False])
def test_unclassified_backend_failure(project, recover):
    run = prepare(project)
    calls = []

    def ask(request, cancel):
        calls.append(request)
        if recover and len(calls) == 2:
            return Responses("recovered")(request, cancel)
        return api.AskResult(
            status=api.AskStatus.FAILED,
            duration_seconds=0.1,
            provenance=api.CliProvenance(tool=request.backend.tool, installed_version="1"),
            delivery="prompt",
            error="tool exit",
        )

    assert runner.execute(run, ask=ask)["status"] == ("done" if recover else "partial")
    assert len(calls) == 2
    assert records.Ledger(run).data["calls"]["response-reader"]["attempts"] == 2
