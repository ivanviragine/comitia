import json
from functools import partial

import pytest
from conftest import fake_preflight
from test_claims import CLAIM, REVIEW
from test_runner import Responses, prepare
from typer.testing import CliRunner

from comitia import commands, diffs, engine, plan, records, runner, service


def test_prior_pr_requires_repository_and_number_but_allows_new_head(project, monkeypatch):
    identity = {"repo": "github.com/org/first", "pr": 42, "head": "a" * 40}
    monkeypatch.setattr(diffs, "fetch_pull_request", lambda *args: "some diff")
    monkeypatch.setattr(diffs, "revision", lambda *args: dict(identity))
    material = [diffs.from_pull_request(project.root, 42)]
    first = prepare(project, REVIEW, material=material)
    runner.execute(first, ask=Responses(CLAIM))
    identity["repo"] = "github.com/org/second"
    for ref in ("last", first.id):
        with pytest.raises(plan.PlanError, match="compatible"):
            prepare(project, REVIEW, material=material, prior=ref)
    other = prepare(project, REVIEW, material=[diffs.from_pull_request(project.root, 42)])
    runner.execute(other, ask=Responses(CLAIM))
    identity.update(repo="github.com/org/first", head="b" * 40)
    run = prepare(project, REVIEW, material=material, prior="last")
    assert records.verify(run)[0].prior == first.id


def test_last_is_resolved_before_approval(project, monkeypatch):
    project.write("recipes/sample.yml", REVIEW)
    monkeypatch.setattr(service, "check", partial(service.check, preflight=fake_preflight))
    cli = CliRunner()
    args = ["sample", "--material", "PRD.md", "--prior", "last", "--json"]
    missing = cli.invoke(commands.app, ["check", *args])
    assert missing.exit_code and "no runs" in json.loads(missing.output)["error"]
    first = prepare(project, REVIEW, material=[project.root / "PRD.md"])
    runner.execute(first, ask=Responses(CLAIM))
    other = project.write("other.md", "other")
    for name, path in [("sample", other), ("unrelated", project.root / "PRD.md")]:
        p, i = service.check(
            project.root,
            name,
            service.load(project.root, "sample"),
            [path],
            preflight=fake_preflight,
        )
        intervening = engine.prepare(project.root, p, i)
        runner.execute(intervening, ask=Responses(CLAIM))
        result = cli.invoke(commands.app, ["check", *args])
        assert json.loads(result.output)["prior"] == first.id
    project.write("moved.md", "moved")
    missing = cli.invoke(
        commands.app, ["check", "sample", "--material", "moved.md", "--prior", "latest", "--json"]
    )
    assert "2 (other.md)" in json.loads(missing.output)["error"]
    assert "3 (" not in missing.output
    checked = cli.invoke(commands.app, ["check", *args])
    assert checked.exit_code == 0, checked.output
    planned = json.loads(checked.output)
    assert planned["prior"] == first.id
    assert f"--prior {first.id}" in planned["run_command"]
    monkeypatch.setattr(commands, "launch", lambda *_: None)
    monkeypatch.setattr(commands.cli, "_approve", lambda *args, **kw: "terminal")
    ran = cli.invoke(commands.app, ["run", *args, "--plan", planned["plan_id"]])
    assert ran.exit_code == 0, (ran.output, ran.exception)


def test_prior_requires_all_pr_repositories_and_numbers(project, monkeypatch):
    repos = {10: "github.com/org/first", 20: "github.com/org/second"}
    monkeypatch.setattr(
        diffs,
        "revision",
        lambda root, number, *args: {"repo": repos[number], "pr": number, "head": "a" * 40},
    )
    monkeypatch.setattr(diffs, "fetch_pull_request", lambda root, number, repo: f"PR {number}")
    material = [diffs.from_pull_request(project.root, n) for n in (10, 20)]
    first = prepare(project, REVIEW, material=material)
    runner.execute(first, ask=Responses(CLAIM))
    assert records.verify(first)[0].destination is None
    for ref in ("last", first.id):
        ok = prepare(project, REVIEW, material=material, prior=ref)
        assert records.verify(ok)[0].prior == first.id
    repos[20] = "github.com/org/third"
    for ref in ("last", first.id):
        with pytest.raises(plan.PlanError, match="compatible"):
            prepare(project, REVIEW, material=material, prior=ref)


def test_last_skips_unreadable_candidates_but_verifies_selected_inputs(project):
    material = [project.root / "PRD.md"]
    first = prepare(project, REVIEW, material=material)
    runner.execute(first, ask=Responses(CLAIM))
    bad = prepare(project, REVIEW, material=material)
    runner.execute(bad, ask=Responses(CLAIM))
    bad.plan.write_text("{")
    ok = prepare(project, REVIEW, material=material, prior="last")
    assert records.verify(ok)[0].prior == first.id
    first.inputs.write_text("{}")
    with pytest.raises(plan.PlanError):
        prepare(project, REVIEW, material=material, prior="last")


def test_pr_snapshot_keeps_original_repo_across_default_changes(project, monkeypatch):
    default = "team/b"
    patches = {("team/a", 10): "same patch", ("team/b", 10): "same patch", ("team/b", 20): "20"}
    requests = []

    def capture(command, root, what):
        if command[:3] == ["gh", "pr", "view"]:
            repo = command[5] if "--repo" in command else "github.com/" + default
            return json.dumps(
                {
                    "url": f"https://{repo}/pull/{command[3]}",
                    "headRefOid": "a" * 40,
                    "number": int(command[3]),
                }
            )
        assert command[:3] == ["gh", "pr", "diff"]
        locator = command[command.index("--repo") + 1]
        assert locator.startswith("github.com/")
        key = (locator.removeprefix("github.com/"), int(command[3]))
        requests.append(key)
        return patches[key]

    monkeypatch.setattr(diffs, "_capture", capture)
    root = project.root
    b10 = diffs.from_pull_request(root, 10)
    b20 = diffs.from_pull_request(root, 20)
    first = prepare(project, REVIEW, material=[b10, b20])
    assert runner.execute(first, ask=Responses(CLAIM))["status"] == "done"
    default = "team/a"
    a10 = diffs.from_pull_request(root, 10)
    assert a10 != b10 and a10.read_bytes() == b10.read_bytes()
    default = "team/b"
    for prior in ["last", first.id]:
        with pytest.raises(plan.PlanError, match="compatible"):
            prepare(project, REVIEW, material=[a10, b20], prior=prior)
    second = prepare(project, REVIEW, material=[a10, b20])
    p, _ = records.verify(second)
    assert p.destination is None
    assert [(r["repo"], r["pr"]) for r in p.pr_revisions] == [
        ("github.com/team/a", 10),
        ("github.com/team/b", 20),
    ]
    assert "team/a#10" in plan.render(p) and "team/b#20" in plan.render(p)
    assert runner.execute(second, ask=Responses(CLAIM))["status"] == "done"
    again = prepare(project, REVIEW, material=[a10, b20], prior="last")
    assert records.verify(again)[0].prior == second.id
    assert requests[-2:] == [("team/a", 10), ("team/b", 20)]
    patches[("team/a", 10)] = "changed"
    with pytest.raises(plan.PlanError, match="changed since capture"):
        prepare(project, REVIEW, material=[a10, b20])


@pytest.mark.parametrize(
    "metadata", [None, {}, {"diff": "other"}, {"pr": 11}, {"pr": 10}, {"pr": 10, "repo": "team/b"}]
)
def test_pr_capture_cannot_be_reassigned_by_damaged_metadata(project, monkeypatch, metadata):
    monkeypatch.setattr(
        diffs, "revision", lambda *args: {"pr": 10, "repo": "github.com/team/a", "head": "a" * 40}
    )
    monkeypatch.setattr(diffs, "fetch_pull_request", lambda *args: "same patch")
    path = diffs.from_pull_request(project.root, 10)
    sidecar = path.with_suffix(".json")
    if metadata is None:
        sidecar.unlink()
    else:
        sidecar.write_text(json.dumps(metadata))
    with pytest.raises(plan.PlanError, match="Capture the PR again"):
        prepare(project, REVIEW, material=[path])


def test_capture_inside_symlinked_project_keeps_its_repository(project, monkeypatch):
    from comitia import contract, store

    alias = project.root.parent / "alias"
    alias.symlink_to(project.root, target_is_directory=True)
    monkeypatch.setenv(store.HOME_ENV, str(alias / "store"))
    identity = {"pr": 42, "repo": "github.com/team/example", "head": "a" * 40}
    monkeypatch.setattr(diffs, "revision", lambda *args: identity)
    monkeypatch.setattr(diffs, "fetch_pull_request", lambda *args: "patch")
    snapshot = diffs.from_pull_request(alias, 42)
    p, inputs = plan.bind(
        alias, "review", contract.parse(REVIEW), [snapshot], preflight=fake_preflight
    )
    assert not plan.recheck(p, inputs, preflight=fake_preflight).refusals
    assert p.destination == identity
    assert store.project_store(alias).resolve() == store.project_store(project.root).resolve()
    run = prepare(project, REVIEW, material=[snapshot])
    assert records.verify(run)[0].destination == identity
    assert runner.execute(run, ask=Responses(CLAIM))["status"] == "done"


def test_repeat_and_post_preview_follow_the_captured_repository(project, monkeypatch):
    from comitia import posting, web

    project.write("recipes/sample.yml", REVIEW)
    repo = "original/project"
    target = {"repo": "github.com/" + repo, "pr": 42, "head": "a" * 40}
    seen = []

    def capture(command, root, what):
        seen.append(command)
        if command[-1] == "number,url,headRefOid":
            assert command[:6] == ["gh", "pr", "view", "42", "--repo", target["repo"]]
            return json.dumps(
                {
                    "number": 42,
                    "headRefOid": target["head"],
                    "url": f"https://github.com/{repo}/pull/42",
                }
            )
        if command[0] == "git":
            return target["head"]
        assert command[command.index("--repo") + 1] == target["repo"]
        return "patch" if command[2] == "diff" else target["head"]

    monkeypatch.setattr(diffs, "_capture", capture)
    root = project.root
    run = prepare(project, REVIEW, material=[diffs.from_pull_request(root, 42, target["repo"])])
    assert runner.execute(run, ask=Responses(CLAIM))["status"] == "done"
    page = web.Service(root, can_approve=False, preflight=fake_preflight)
    form = page.run(str(run.id))["repeat"]
    assert form["pr_run"] == run.id and form["pr_repo"] == target["repo"]
    assert page.check(form)["plan"]["destination"] == target
    with pytest.raises(web.ApiError, match="does not match"):
        page.check({**form, "pr": 99})
    seen.clear()
    assert posting.compose(root, run).destination == target
    assert [args[2] for args in seen] == ["view", "diff"]
    repo = "renamed/project"
    with pytest.raises(web.ApiError, match="Capture the PR again"):
        page.check(form)


def test_same_repository_name_on_different_hosts(project, monkeypatch):
    from comitia import posting

    default = "git.example.org"

    def capture(command, root, what):
        if command[:3] == ["gh", "pr", "view"]:
            repo = command[5] if "--repo" in command else default + "/team/app"
            return json.dumps(
                {"number": 42, "headRefOid": "a" * 40, "url": f"https://{repo}/pull/42"}
            )
        assert command[command.index("--repo") + 1] == expected + "/team/app"
        return "same patch"

    monkeypatch.setattr(diffs, "_capture", capture)
    expected = default
    enterprise = diffs.from_pull_request(project.root, 42)
    default = expected = "github.com"
    public = diffs.from_pull_request(project.root, 42)
    assert enterprise != public
    expected = "git.example.org"
    run = prepare(project, REVIEW, material=[enterprise])
    assert records.verify(run)[0].destination["repo"] == "git.example.org/team/app"
    assert runner.execute(run, ask=Responses(CLAIM))["status"] == "done"
    sent = []

    def deliver(root, args, payload):
        sent.append(args)
        return {"html_url": "https://git.example.org/team/app/pull/42#review"}

    monkeypatch.setattr(posting, "_gh", deliver)
    preview = posting.compose(project.root, run)
    posting.send(project.root, run, preview, approved_via="test")
    [args] = sent
    assert args[args.index("--hostname") + 1] == "git.example.org"
    assert "repos/team/app/pulls/42/reviews" in args
    expected = default
    with pytest.raises(plan.PlanError, match="compatible"):
        prepare(project, REVIEW, material=[public], prior=run.id)


def test_prior_uses_verified_destination_after_sidecar_loss(project, monkeypatch):
    monkeypatch.setattr(
        diffs, "revision", lambda *args: {"repo": "github.com/team/a", "pr": 10, "head": "a" * 40}
    )
    monkeypatch.setattr(diffs, "fetch_pull_request", lambda *args: "old")
    old = diffs.from_pull_request(project.root, 10)
    previous = prepare(project, REVIEW, material=[old])
    assert runner.execute(previous, ask=Responses(CLAIM))["status"] == "done"
    old.with_suffix(".json").write_text('{"pr":10}')
    monkeypatch.setattr(diffs, "fetch_pull_request", lambda *args: "updated")
    new = diffs.from_pull_request(project.root, 10)
    assert (
        records.verify(prepare(project, REVIEW, material=[new], prior="last"))[0].prior
        == previous.id
    )


@pytest.mark.parametrize("response", ["{}", "null", "broken", '{"number":42,"url":null}'])
def test_invalid_github_reply_is_a_diff_error(project, monkeypatch, response):
    monkeypatch.setattr(diffs, "_capture", lambda *a: response)
    with pytest.raises(diffs.DiffError, match="Invalid pull request identity"):
        diffs.revision(project.root, 42)


def test_legacy_hostless_run_never_targets_a_default_host(project, monkeypatch):
    from comitia import posting, store, web

    project.write("recipes/sample.yml", REVIEW)
    root = project.root
    repo = "github.com/team/app"
    with monkeypatch.context() as setup:
        setup.setattr(diffs, "revision", lambda *a: {"repo": repo, "pr": 42, "head": "a" * 40})
        setup.setattr(diffs, "fetch_pull_request", lambda *a: "patch")
        path = diffs.from_pull_request(root, 42)
        run = prepare(project, REVIEW, material=[path])
        assert runner.execute(run, ask=Responses(CLAIM))["status"] == "done"
    p, _ = records.verify(run)
    p.destination["repo"] = "team/app"
    p.plan_id = plan._hash(p)
    store.write_json(run.plan, p.dump())
    path.with_suffix(".json").write_text('{"pr":42}')
    monkeypatch.setattr(diffs, "_capture", lambda *a: pytest.fail("unexpected GitHub request"))
    page = web.Service(root, can_approve=False, preflight=fake_preflight)
    assert not page.run(str(run.id)).get("repeat")
    with pytest.raises(web.ApiError, match="PR host"):
        page.check({"recipe": "sample", "pr": 42, "pr_run": run.id})
    with pytest.raises(posting.StalePullRequestError, match="PR host"):
        posting.compose(root, run)
    assert posting.compose(root, run, local=True).destination is None


@pytest.mark.parametrize("damage", ["capture", "findings", "seal", "missing-seal"])
def test_last_suggests_verified_older_review_without_switching_silently(project, damage):
    material = [project.root / "PRD.md"]
    first, damaged = [prepare(project, REVIEW, material=material) for _ in range(2)]
    for run in first, damaged:
        assert runner.execute(run, ask=Responses(CLAIM))["status"] == "done"
    if damage == "capture":
        next(damaged.material.iterdir()).unlink()
    elif damage == "findings":
        damaged.findings.unlink()
    else:
        ledger = records.Ledger(damaged)
        if damage == "missing-seal":
            del ledger.data["sealed"]
        else:
            del ledger.data["sealed"]["digest"]
        ledger.save()
    with pytest.raises(plan.PlanError, match=f"verify review {damaged.id}.*--prior {first.id}"):
        prepare(project, REVIEW, material=material, prior="last")
    from comitia import findings, store

    with pytest.raises((plan.PlanError, findings.FindingError, store.StoreError)):
        prepare(project, REVIEW, material=material, prior=damaged.id)
    chosen = prepare(project, REVIEW, material=material, prior=first.id)
    assert records.verify(chosen)[0].prior == first.id


def test_recheck_refuses_a_seal_copied_from_a_different_run(project):
    material = [project.root / "PRD.md"]
    first, second = [prepare(project, REVIEW, material=material) for _ in range(2)]
    for run in first, second:
        assert runner.execute(run, ask=Responses(CLAIM))["status"] == "done"
    ledger = records.Ledger(second)
    ledger.data["sealed"] = records.Ledger(first).data["sealed"]
    ledger.save()
    with pytest.raises(plan.PlanError, match="Prior exchange"):
        prepare(project, REVIEW, material=material, prior=second.id)


def test_recheck_rejects_erased_claims_before_sizing_quota(project):
    material = [project.root / "PRD.md"]
    first = prepare(project, REVIEW, material=material)
    assert runner.execute(first, ask=Responses(CLAIM))["status"] == "done"
    outcome = json.loads(first.findings.read_text())
    outcome["findings"] = []
    first.findings.write_text(json.dumps(outcome))
    with pytest.raises(plan.PlanError, match="sealed participant claims"):
        prepare(project, REVIEW, material=material, prior=first.id)


@pytest.mark.parametrize("field,value", [("first_run", 42), ("refreshed_in", 1), ("turns", [])])
def test_prior_rejects_changed_citation_origins(project, field, value):
    material = [project.root / "PRD.md"]
    first = prepare(project, REVIEW, material=material)
    assert runner.execute(first, ask=Responses(CLAIM))["status"] == "done"
    data = json.loads(first.findings.read_text())
    assert data["findings"][0].get(field) != value
    data["findings"][0][field] = value
    first.findings.write_text(json.dumps(data))
    with pytest.raises(plan.PlanError, match="sealed participant claims"):
        prepare(project, REVIEW, material=material, prior=first.id)


def test_matching_identity_survives_unrelated_plan_damage(project):
    material = [project.root / "PRD.md"]
    first, damaged = [prepare(project, REVIEW, material=material) for _ in range(2)]
    for run in first, damaged:
        runner.execute(run, ask=Responses(CLAIM))
    data = json.loads(damaged.plan.read_text())
    data["max_sessions"] = "broken"
    damaged.plan.write_text(json.dumps(data))
    with pytest.raises(plan.PlanError, match=f"verify review {damaged.id}.*--prior {first.id}"):
        prepare(project, REVIEW, material=material, prior="last")
    assert (
        records.verify(prepare(project, REVIEW, material=material, prior=first.id))[0].prior
        == first.id
    )
    # Damage in a different review must not interfere.
    data["material"][0]["path"] = "other.md"
    damaged.plan.write_text(json.dumps(data))
    assert (
        records.verify(prepare(project, REVIEW, material=material, prior="last"))[0].prior
        == first.id
    )


@pytest.mark.parametrize("ref", ["last", "number"])
def test_prior_allows_inline_lead_model_changes_but_keeps_exchange(project, ref):
    from test_routing import PANEL

    spec = PANEL.replace(
        "type: transcript, source: exchange", "type: findings, source: participants"
    )
    material = [project.root / "PRD.md"]
    first = prepare(project, spec, material=material)
    script = Responses(
        '{"final":"done"}', '[{"title":"risk","severity":"blocker","turns":["lead-0"]}]'
    )
    assert runner.execute(first, ask=script)["status"] == "done"
    prior = first.id if ref == "number" else ref
    revised = spec.replace(
        "tool: claude, authority: moderate",
        "tool: codex, model: gpt-6.2, effort: high, authority: moderate",
    )
    second = prepare(project, revised, material=material, prior=prior)
    current, inputs = records.verify(second)
    assert current.seat("lead").model == "gpt-6.2"
    assert inputs.prior_evidence["outcome"]["findings"][0]["id"] == "F1"
    for incompatible in (
        revised.replace("private", "shared"),
        revised.replace("moderate", "decide"),
        revised.replace("max_rounds: 2", "max_rounds: 3"),
    ):
        with pytest.raises(plan.PlanError, match="compatible"):
            prepare(project, incompatible, material=material, prior=prior)
