import importlib
import json

import pytest
from test_contract import BASE
from typer.testing import CliRunner

from comitia import api, commands


def test_every_name_it_lists_imports() -> None:
    module = importlib.import_module("comitia.api")
    assert sorted(module.__all__) == module.__all__
    for name in module.__all__:
        assert getattr(module, name) is not None, name
    star: dict[str, object] = {}
    exec("from comitia.api import *", star)
    assert set(module.__all__) <= set(star)


def test_api_matches_cli(project):
    text = BASE.replace("tool: claude", "human: true")
    project.write("recipes/advice.yml", text)
    p, i = api.check(project.root, "advice", api.load(project.root, "advice"), [], goal="ship?")
    seen = []
    assert api.present(p, i, seen.append) == p.plan_id and seen
    for verb in ["check", "consult"]:
        result = CliRunner().invoke(commands.app, [verb, "advice", "--goal", "ship?", "--json"])
        assert result.exit_code == 0, result.output
        assert json.loads(result.output)["plan_id"] == p.plan_id
    with pytest.raises(api.PlanError):
        api.start(p, i, p.plan_id, lambda policy: "")
    r = api.start(p, i, p.plan_id, lambda policy: "user")
    assert api.execute(r)["status"] == "waiting"
    pending = api.report(r)["pending"]
    api.resume(
        r, lambda policy: "user", role="chair", request_id=pending["id"], reply='{"final":"ship"}'
    )
    assert api.execute(r)["status"] == "done"
    assert api.report(r)["outputs"]["result"]["value"] == "ship"
