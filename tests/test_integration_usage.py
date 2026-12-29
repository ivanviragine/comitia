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
    assert data["insights_v1"]["phases"]["claims"]["returned"] > 0
    assert "members" not in str(data["insights_v1"])
    text = CliRunner().invoke(commands.app, ["report", str(run.id), "--insights"])
    assert text.exit_code == 0 and "previously open revisited" in text.stdout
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
    assert "insights_v1" not in data
    assert "completed" not in data and "usage_by_role" not in data
    assert "secret" not in out.stdout


def test_launch_key_is_recoverable_at_the_approval_boundary(project, monkeypatch):
    key = uuid4().hex
    args = checked(project, key)
    update = store.RunFolder.update_state

    def crash(self, **changes):
        result = update(self, **changes)
        if changes.get("approved_via"):
            raise OSError("approval already published")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(store.RunFolder, "update_state", crash)
        with pytest.raises(OSError, match="approval already"):
            service.start(*args, lambda _: "user")
    assert integration.lookup(project.root, key).id == 1
    with pytest.raises(integration.ExistingLaunchError):
        service.start(*args, lambda _: "user")
    assert len(store.run_ids(project.root)) == 1


def test_renamed_document_labels_the_prior_evidence_with_its_original_name(project):
    from test_claims import CLAIM, REVIEW

    project.write("recipes/review.yml", REVIEW)
    first = service.start(*checked(project, uuid4().hex), lambda _: "terminal")
    assert runner.execute(first, ask=Responses(CLAIM))["status"] == "done"
    project.write("next.md", "Updated")
    second = service.start(
        *checked(project, uuid4().hex, path="next.md", prior=first.id), lambda _: "terminal"
    )
    script = Responses("[]", '{"F1":{"verdict":"open","reason":"still applies"}}')
    assert runner.execute(second, ask=script)["status"] == "done"
    info = integration.projection(second, runner.report(second))["insights_v1"]
    assert info["rechecked"] == info["still_open"] == 1
    assert info["new_open"] == info["resolved"] == 0
    prompt = script.prompts[-1]
    assert '"name": "PRD.md"' in prompt and '"name": "next.md"' in prompt


def test_browser_omits_repeat_for_an_integration_launch(project):
    from test_claims import CLAIM, REVIEW

    from comitia import web

    project.write("recipes/review.yml", REVIEW)
    run = service.start(*checked(project, uuid4().hex), lambda _: "terminal")
    assert runner.execute(run, ask=Responses(CLAIM))["status"] == "done"
    page = web.Service(project.root, can_approve=True)
    assert page.run(str(run.id))["repeat"] is None


def test_decisions_and_findings_are_distinct():
    rows = [{"id": "F1", "status": "open", "first_run": 3, "raised_by": ["x", "x", "y"]}]
    outputs = {"a": {"type": "decision", "value": "yes"}, "b": {"type": "decision", "value": None}}
    stats = integration.outcomes(outputs, rows + rows, 3, None, set())
    assert stats["decisions"] == stats["missing_outputs"] == 1
    assert stats["open"] == stats["new_open"] == stats["corroborated_open"] == 1
    assert "yes" not in str(stats)
    rows[0]["history"] = [{"run": 3, "status": "open"}, {"run": 4, "status": "open"}]
    assert integration.outcomes(outputs, rows, 4, 3, set())["rechecked"] == 0
    assert integration.outcomes(outputs, rows, 4, 3, {"F1"})["rechecked"] == 1
