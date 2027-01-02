"""An icon is a picture of a participant. It never changes what the participant is or is told."""

import json
import re
from pathlib import Path

import pytest
from conftest import fake_preflight
from crossby import api
from test_claims import CLAIM, REVIEW
from test_routing import PANEL
from test_runner import Responses, prepare

from comitia import contract, engine, plan, records, revisions, runner, store, web
from comitia.web import chat

ICON = REVIEW.replace("tool: claude", "tool: claude, icon: architect")


def test_every_icon_is_drawn():
    """The page has a color for each, and Crossby a drawing."""
    script = (Path(web.__file__).parent / "static" / "faces.js").read_text(encoding="utf-8")
    colors = script.split("const ICONS = {", 1)[1].split("\n};", 1)[0]
    assert tuple(re.findall(r'(\w+): "\d"', colors)) == contract.ICONS
    drawn = set(re.findall(r'^  (\w+): "[Mm]', api.icons_script().decode(), re.MULTILINE))
    assert drawn >= {*contract.ICONS, "lead", "synthesizer"}


def test_an_icon_survives_the_editor():
    assert ICON != REVIEW
    spec = contract.parse(ICON)
    assert contract.parse(contract.render(spec)) == spec
    assert "icon: architect" in contract.render(spec)


@pytest.mark.parametrize(
    "text",
    [
        REVIEW.replace("tool: claude", "tool: claude, icon: wizard"),
        REVIEW.replace("tool: claude", "tool: claude, icon: ''"),
        "lead: {human: true, authority: decide, icon: cto}\n" + REVIEW,
    ],
)
def test_only_known_icons_and_only_for_participants(text):
    with pytest.raises(ValueError, match="icon"):
        contract.parse(text)


def test_a_synthesizer_has_no_icon():
    with pytest.raises(ValueError, match="only participants"):
        contract.Synthesizer(tool="claude", icon="editor")


def test_a_person_can_have_an_icon():
    assert contract.Participant(human=True, icon="cto").icon == "cto"


def test_an_icon_changes_only_the_recipe_in_the_plan(project):
    plain, same = (prepare(project, text) for text in (REVIEW, ICON))
    asked = []
    for run in (plain, same):
        seen = []

        def ask(request, cancel, seen=seen, path=str(run.path)):
            # Everything the tool is given, apart from the folder of this run.
            seen.append(repr(request).replace(path, "RUN"))
            return Responses(CLAIM)(request, cancel)

        assert runner.execute(run, ask=ask)["status"] == "done"
        asked.append(seen)
    assert asked[0] == asked[1] and "architect" not in str(asked)
    before, after = (records.verify_plan(run).dump() for run in (plain, same))
    assert after["spec"]["participants"]["reader"].pop("icon") == "architect"
    for body in (before, after):
        for key in ("plan_id", "recipe_sha"):
            body.pop(key)
    assert before == after


def test_plans_without_an_icon_stay_as_they_were(project):
    saved = store.read_json(prepare(project, REVIEW).plan)
    assert "icon" not in json.dumps(saved["spec"])


def test_a_saved_plan_outlives_its_icon():
    """A later version can drop an icon without losing the runs that used it."""
    data = contract.parse(ICON).model_dump(mode="json")
    data["participants"]["reader"]["icon"] = "retired"
    with pytest.raises(ValueError, match="choose one of"):
        contract.Recipe.model_validate(data)
    assert contract.Recipe.model_validate(data, context="saved_plan")


def test_a_new_icon_keeps_the_earlier_review(project):
    project.write("recipes/review.yml", REVIEW)
    first, _ = project.plan()
    run = engine.prepare(project.root, *project.plan())
    assert runner.execute(run, ask=Responses(CLAIM))["status"] == "done"
    project.write("recipes/review.yml", ICON)
    again, _ = project.plan(prior=str(run.id))
    assert not again.refusals and again.prior == run.id
    assert again.spec != first.spec
    found, _, _ = revisions.resolve_prior(
        project.root, "last", "review", again.spec, again.material, [], recipe_file="review.yml"
    )
    assert found.id == run.id


def test_a_new_icon_keeps_the_earlier_exchange(project):
    run = prepare(project, PANEL)
    runner.execute(run, ask=Responses('{"to":["a"],"question":"test?"}', "x", '{"final":"done"}'))
    text = PANEL.replace("transcript, source: exchange", "findings, source: participants")
    spec = contract.parse(text)
    people = dict(spec.participants)
    people["a"] = people["a"].model_copy(update={"icon": "tester"})
    spec = spec.model_copy(update={"participants": people})
    p, i = plan.bind(project.root, "new", spec, [], source=run.id, preflight=fake_preflight)
    assert not p.refusals and engine.prepare(project.root, p, i)


def test_a_chat_keeps_the_name_and_instructions_of_an_agent_with_an_icon():
    agent = {"id": "claude", "tool": "claude"}
    plain, drawn = (
        chat.recipe([one]).participants for one in (agent, {**agent, "icon": "security"})
    )
    assert list(plain) == list(drawn) == ["claude"]
    assert drawn["claude"].instructions == plain["claude"].instructions == chat.INSTRUCTIONS
    assert drawn["claude"].model_copy(update={"icon": None}) == plain["claude"]


def test_your_turn_shows_the_icons_and_tools_of_the_people_it_names(project):
    text = PANEL.replace("lead: {tool: claude", "lead: {human: true").replace(
        "a: {tool: claude}", "a: {tool: claude, icon: tester}"
    )
    run = prepare(project, text)
    assert runner.execute(run, ask=Responses())["status"] == "waiting"
    view = web.Service(project.root, can_approve=False).run(str(run.id))
    assert view["icons"] == {"a": "tester", "b": None}
    assert view["tools"] == {"a": "claude", "b": "claude"}
    assert "plan" not in view and "roster" not in view
