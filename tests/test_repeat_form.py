from conftest import fake_preflight
from test_binding import DIRECT
from test_claims import CLAIM, REVIEW
from test_runner import Responses, prepare

from comitia import diffs, runner, web


def test_recheck_from_a_saved_range(project, monkeypatch):
    monkeypatch.setattr(diffs, "_capture", lambda *a: "a patch")
    project.write("recipes/sample.yml", REVIEW)
    run = prepare(project, REVIEW, material=[diffs.from_range(project.root, "feature/one")])
    page = web.Service(project.root, can_approve=False, preflight=fake_preflight)
    assert not page.run(str(run.id)).get("repeat")
    runner.execute(run, ask=Responses(CLAIM))
    form = page.run(str(run.id))["repeat"]
    assert form["diff"] == "feature/one" and form["material"] == []
    assert form["prior"] == run.id
    assert page.check(form)["plan"]["prior"] == run.id


def test_repeat_goal_with_params(project):
    recipe = DIRECT + "parameters: {limit: integer}\n"
    run = prepare(project, recipe, params={"limit": 7}, goal="make a plan")
    runner.execute(run, ask=Responses("ok"))
    repeat = web.Service(project.root, can_approve=False).run(str(run.id))["repeat"]
    assert repeat["goal"] == "make a plan" and repeat["params"] == {"limit": 7}
    assert "prior" not in repeat
