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
    project.write("recipes/sample.yml", recipe)
    run = prepare(project, recipe, params={"limit": 7}, goal="make a plan")
    runner.execute(run, ask=Responses("ok"))
    repeat = web.Service(project.root, can_approve=False).run(str(run.id))["repeat"]
    assert repeat["goal"] == "make a plan" and repeat["params"] == {"limit": 7}
    assert "prior" not in repeat


def test_browser_does_not_substitute_a_catalog_recipe_for_a_cli_file(project):
    from comitia import service

    project.write("sample", DIRECT)
    project.write("recipes/sample.yml", DIRECT.replace("reader:", "other:"))
    assert "reader" in service.load(project.root, "sample").roles
    run = prepare(project, DIRECT)
    runner.execute(run, ask=Responses("ok"))
    page = web.Service(project.root, can_approve=False, preflight=fake_preflight)
    assert page.run(str(run.id))["repeat"] is None
    assert page.check({"recipe": "sample", "goal": "go"})["plan"]["recipe_file"] == "sample.yml"


def test_root_file_identical_to_builtin_is_still_a_file(project):
    from comitia import engine, recipe, service

    name = "second-opinion"
    file = project.write(name, recipe.builtins()[name])
    p, inputs = service.check(
        project.root,
        name,
        service.load(project.root, name),
        [],
        goal="go",
        preflight=fake_preflight,
    )
    assert p.recipe == "./second-opinion"
    run = engine.prepare(project.root, p, inputs)
    assert runner.execute(run, ask=Responses("ok"))["status"] == "done"
    file.unlink()
    assert web.Service(project.root, can_approve=False).run(str(run.id))["repeat"] is None
