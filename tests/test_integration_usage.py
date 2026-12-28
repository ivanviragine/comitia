"""Use real approval, recovery, accounting and review code with scripted providers."""

import json
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from conftest import fake_preflight
from test_runner import Responses
from typer.testing import CliRunner

from comitia import commands, integration, plan, records, runner, service, store


def checked(project, key, origin="one", path="PRD.md", prior=None):
    p, i = service.check(
        project.root,
        "review",
        service.load(project.root, "review"),
        [project.root / path],
        goal="review",
        prior=prior,
        preflight=fake_preflight,
        launch_key=key,
        origin=origin,
    )
    return p, i, service.present(p, i, lambda _: None)


def test_double_launch_and_recovery(project):
    key = uuid4().hex
    args = checked(project, key)

    def start(_):
        try:
            return service.start(*args, lambda _: "terminal")
        except integration.ExistingLaunchError:
            return None

    with ThreadPoolExecutor(2) as pool:
        runs = list(pool.map(start, range(2)))
    [run] = [f for f in runs if f]
    assert not plan.recheck(*args[:2], preflight=fake_preflight).refusals
    with pytest.raises(plan.PlanError, match="already bound"):
        service.start(*checked(project, key, origin="other"), lambda _: "terminal")

    def ask(req, cancel):
        assert any(c["attempt_ids"] for c in records.Ledger(run).data["calls"].values())
        return Responses("[]")(req, cancel)

    assert runner.execute(run, ask=ask)["status"] == "done"
    (project.root / "PRD.md").unlink()
    out = CliRunner().invoke(commands.app, ["integration", "--launch-key", key, "--json"])
    assert out.exit_code == 0, out.output
    data = json.loads(out.stdout)
    assert data["integration_version"] == 1
    assert data["run"] == run.id and data["completed"]
    assert data["outputs"][data["primary"]]["value"] == []
    assert data["usage_summary_v1"]["returned"] > 0
    assert "members" not in data["usage_summary_v1"]
    project.write("other/next.md", "# New revision")
    p, _, _ = checked(project, uuid4().hex, path="other/next.md", prior=run.id)
    assert p.prior == run.id
    with pytest.raises(plan.PlanError, match="Incompatible"):
        checked(project, uuid4().hex, "other", "other/next.md", run.id)


def test_incomplete_and_changed_approval(project):
    key = uuid4().hex
    args = checked(project, key)
    with pytest.raises(plan.PlanError, match="Approval required"):
        service.start(*args, lambda _: "")
    assert not store.run_ids(project.root)
    args[0].origin = "changed"
    with pytest.raises(plan.PlanError, match="Plan changed"):
        service.start(*args, lambda _: "terminal")
    path = store.project_store(project.root) / "launches" / (key + ".json")
    store.write_json(path, {"plan_digest": "interrupted"})
    with pytest.raises(plan.PlanError, match="incomplete"):
        service.start(*checked(project, key), lambda _: "terminal")
    assert not store.run_ids(project.root)


def test_anonymous_launch_recovers_only_nonprivate_binding(project):
    from test_delphi import DELPHI, enforced

    from comitia import contract

    key = uuid4().hex
    p, i = service.check(
        project.root,
        "sample",
        contract.parse(DELPHI),
        [project.root / "PRD.md"],
        goal="estimate",
        preflight=enforced,
        origin="one",
        launch_key=key,
    )
    folder = service.start(p, i, service.present(p, i, lambda _: None), lambda _: "terminal")
    assert runner.execute(folder, ask=Responses("1", "2", "3", "1", "2", "3"))["status"] == "done"
    out = CliRunner().invoke(commands.app, ["integration", "--launch-key", key, "--json"])
    assert out.exit_code == 0, out.output
    data = json.loads(out.stdout)
    assert data["plan_id"] == p.plan_id and data["launch_key"] == key
    assert data["origin"] == "one" and data["integration_version"] == 1
    assert data["declared"]["estimate"] == "aggregate"
    assert data["usage_summary_v1"] == {"withheld": True}
    assert "completed" not in data and "usage_by_role" not in data
    assert "secret" not in out.stdout
