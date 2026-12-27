import threading

import pytest
from test_routing import PANEL
from test_runner import Responses, prepare

from comitia import runner


@pytest.mark.parametrize("visibility", ["shared", "private"])
def test_addressed_agents_overlap_without_seeing_same_wave_replies(project, visibility):
    run = prepare(project, PANEL.replace("private", visibility))
    barrier = threading.Barrier(2, timeout=3)
    chair = Responses('{"to":["b","a"],"question":"evaluate"}', '{"final":"done"}')

    def ask(request, cancel):
        role = request.prompt.split()[1]
        if role == "lead":
            return chair(request, cancel)
        assert "reply from" not in request.prompt
        barrier.wait()
        return Responses("reply from " + role)(request, cancel)

    assert runner.execute(run, ask=ask)["status"] == "done"
    final = chair.prompts[-1]
    assert final.index("reply from b") < final.index("reply from a")
