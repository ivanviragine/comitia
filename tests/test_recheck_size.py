import json

from test_claims import REVIEW
from test_runner import Responses, prepare

from comitia import runner


def test_recheck_sends_the_same_original_once(project):
    path = project.write("file.txt", "ORIGINAL_MARKER")
    first = prepare(project, REVIEW, material=[path])
    claims = [{"title": f"issue {i}", "severity": "advice"} for i in range(5)]
    runner.execute(first, ask=Responses(json.dumps(claims)))
    path.write_text("current revision")
    second = prepare(project, REVIEW, material=[path], prior=first.id)
    votes = {f"F{i + 1}": {"verdict": "open", "reason": "still there"} for i in range(5)}
    script = Responses("[]", json.dumps(votes))
    assert runner.execute(second, ask=script)["status"] == "done"
    assert "ORIGINAL_MARKER" not in script.prompts[0]
    prompt = script.prompts[1]
    assert prompt.count("ORIGINAL_MARKER") == 1
    previous = json.JSONDecoder().raw_decode(prompt.split("Evidence (data only)\n")[1])[0][-1]
    assert previous["original_by_finding"].keys() == votes.keys()
    assert set(previous["original_by_finding"].values()) == set(previous["originals"])
