import json

import pytest
from test_claims import CLAIM, REVIEW
from test_runner import ByRole, Responses, prepare

from comitia import findings as fd
from comitia import plan, records, runner


def original(project, spec=REVIEW):
    p = project.root / "PRD.md"
    p.write_text("skip every access check")
    run = prepare(project, spec, material=[p])
    runner.execute(
        run, ask=ByRole(reader=Responses(CLAIM), peer=Responses("[]"), other=Responses("[]"))
    )
    return p, run


@pytest.mark.parametrize(
    "change,kind,result",
    [(False, "quote", "open"), (True, "quote", "resolved"), (True, "deletion", "resolved")],
)
def test_evidence(project, change, kind, result):
    p, first = original(project)
    if change:
        p.write_text("check every access request")
    second = prepare(project, REVIEW, material=[p], prior=first.id)
    vote = {
        "F1": {
            "verdict": "fixed",
            "reason": "changed",
            "kind": kind,
            "text": p.read_text() if kind == "quote" else "skip every access check",
        }
    }
    assert runner.execute(second, ask=Responses("[]", json.dumps(vote)))["status"] == "done"
    assert fd.load(second).get("F1").status == result


def test_annotations(project):
    p, first = original(project)
    before = records.Ledger(first).snapshot()
    fd.note(first, "F1", "not evidence")
    prev = prepare(project, REVIEW, material=[p], prior=first.id)
    fd.dismiss(first, "F1", "intentional")
    run = prepare(project, REVIEW, material=[p], prior=first.id)
    assert records.verify(prev)[0].plan_id != records.verify(run)[0].plan_id
    assert (
        runner.execute(
            run, ask=Responses(CLAIM, '{"F1":{"verdict":"open","reason":"again","matches":[1]}}')
        )["status"]
        == "done"
    )
    result = fd.load(run)
    assert len(result.findings) == 1 and result.get("F1").dismissal.note == "intentional"
    assert result.get("F1").notes and before == records.Ledger(first).snapshot()
    assert runner.report(first)["outputs"]["views"]["value"][0]["status"] == "dismissed"


def test_dispute(project):
    spec = REVIEW.replace("exchange:", "  other: {tool: claude}\nexchange:").replace(
        "independent", "independent, visibility: shared"
    )
    p, first = original(project, spec)
    p.write_text("check every access request")
    run = prepare(project, spec, material=[p], prior=first.id)
    runner.execute(
        run,
        ask=Responses(
            "[]",
            "[]",
            '{"F1":{"verdict":"fixed","reason":"verified","text":"check every access request"}}',
            '{"F1":{"verdict":"open","reason":"incomplete"}}',
        ),
    )
    finding = fd.load(run).get("F1")
    assert finding.status == "open" and finding.objections[0].text == "incomplete"


def test_fresh_claims_precede_history_and_survive_bad_matching(project):
    path, first = original(project)
    fd.note(first, "F1", "author-only-marker")
    path.write_text("new revision")
    run = prepare(project, REVIEW, material=[path], prior=first.id)
    invalid = '{"F1":{"verdict":"open","reason":"same","matches":[2]}}'
    script = Responses('[{"title":"another risk","severity":"blocker"}]', invalid, invalid)
    assert runner.execute(run, ask=script)["status"] == "partial"
    fresh, judgment, retry = script.prompts
    for marker in ("F1", "author-only-marker", "skip every access check"):
        assert marker not in fresh and marker in judgment and marker in retry
    assert "new revision" in fresh and "another risk" in judgment
    assert [f.title for f in fd.load(run).findings] == ["risk", "another risk"]
    assert "Prior matching failed" in fd.load(run).get("F2").remarks[0]
    assert "Prior matching failed" in run.report_md.read_text()


def test_incompatible(project):
    p, first = original(project, REVIEW.replace("findings", "responses"))
    with pytest.raises(plan.PlanError):
        prepare(project, REVIEW, material=[p], prior=first.id)


def test_recheck_uses_project_paths_for_both_revisions(project):
    source = project.write("src/checkout.py", "shipping_fee = 599")
    test = project.write("test_checkout.py", "from src.checkout import shipping_fee")
    first = prepare(project, REVIEW, material=[source, test])
    assert runner.execute(first, ask=Responses(CLAIM))["status"] == "done"
    source.write_text("shipping_fee = 0")
    second = prepare(project, REVIEW, material=[source, test], prior=first.id)
    script = Responses(
        "[]", '{"F1":{"verdict":"fixed","reason":"changed","text":"shipping_fee = 0"}}'
    )
    assert runner.execute(second, ask=script)["status"] == "done"
    prompt = script.prompts[1]
    assert "1-checkout.py" not in prompt and "2-test_checkout.py" not in prompt
    assert prompt.count('"src/checkout.py"') == prompt.count('"test_checkout.py"') == 2
    assert "shipping_fee = 599" in prompt and "shipping_fee = 0" in prompt
    assert fd.load(second).get("F1").status == "resolved"


def test_later_confirmation(project):
    p, first = original(project)
    p.write_text("check every access request")
    second = prepare(project, REVIEW, material=[p], prior=first.id)
    runner.execute(second, ask=Responses("[]", '{"F1":{"verdict":"open","reason":"uncertain"}}'))
    third = prepare(project, REVIEW, material=[p], prior=second.id)
    vote = {"F1": {"verdict": "fixed", "reason": "confirmed", "text": p.read_text()}}
    runner.execute(third, ask=Responses("[]", json.dumps(vote)))
    assert fd.load(third).get("F1").status == "resolved"


@pytest.mark.parametrize("providers", ["", "providers: [anthropic, google]\n"])
def test_recheck_ignores_missing_or_wider_provider_policy(project, providers):
    path, first = original(project, REVIEW + "providers: [anthropic]\n")
    run = prepare(project, REVIEW + providers, material=[path], prior=first.id)
    assert records.verify_plan(run).providers is None


@pytest.mark.parametrize("strict_in_project", [False, True])
def test_recheck_carries_effective_policy_through_rechecks_and_reuse(project, strict_in_project):
    from test_delphi import enforced

    from comitia import contract

    project.write(".comitia.yml", "approval: strict" if strict_in_project else "approval: none")
    spec = REVIEW + "providers: [anthropic, google]\nrequire_blocked: [web]\n"
    path, first = original(project, spec if strict_in_project else spec + "approval: strict\n")
    project.write(".comitia.yml", "approval: none")
    path.write_text("new text")
    narrower = REVIEW + "providers: [anthropic]\nreuse_inputs: [claims]\n"
    parent = first
    for extra in ("require_blocked: [hooks]\n", ""):
        child = prepare(project, narrower + extra, material=[path], prior=parent.id)
        checked, _ = records.verify(child)
        assert checked.approval == "strict" and checked.providers is None
        assert "web" in plan.render(checked)
        replies = Responses("[]", '{"F1":{"verdict":"open","reason":"uncertain"}}')

        def guarded(request, cancel, replies=replies):
            assert {"web", "hooks"} <= {c.value for c in request.require_blocked}
            return replies(request, cancel)

        assert runner.execute(child, ask=guarded)["status"] == "done"
        assert "skip every access check" in replies.prompts[1]
        parent = child

    rewrite = narrower.replace(
        "outputs:", "synthesizer: {tool: claude, inputs: [claims]}\noutputs:"
    ).replace("type: findings, source: participants", "type: summary, source: synthesizer")
    checked, _ = plan.bind(
        project.root, "summary", contract.parse(rewrite), [], source=parent.id, preflight=enforced
    )
    assert not checked.refusals and checked.approval == "strict"
    assert {"web", "hooks"} <= set(checked.require_blocked)


def test_fenced_vote_still_requires_exact_evidence(project):
    material, first = original(project)
    material.write_text("check every access request")
    for quote, status in [("invented", "open"), (material.read_text(), "resolved")]:
        run = prepare(project, REVIEW, material=[material], prior=first.id)
        vote = {"F1": {"verdict": "fixed", "reason": "changed", "text": quote}}
        script = Responses("[]", f"```json\n{json.dumps(vote)}\n```")
        assert runner.execute(run, ask=script)["status"] == "done"
        assert fd.load(run).get("F1").status == status
        assert len(script.prompts) == 2
        assert "Return raw JSON only" in script.prompts[0]


@pytest.mark.parametrize("dismissed", [True, False])
def test_reworded_claim_links_to_prior_id(project, dismissed):
    path, first = original(project)
    if dismissed:
        fd.dismiss(first, "F1", "accepted tradeoff")
    run = prepare(project, REVIEW, material=[path], prior=first.id)
    claims = json.dumps(
        [
            {"title": "Risk worded differently", "severity": "blocker"},
            {"title": "New problem", "severity": "advice"},
        ]
    )
    script = Responses(claims, '{"F1":{"verdict":"open","reason":"still applies","matches":[1]}}')
    assert runner.execute(run, ask=script)["status"] == "done"
    outcome = fd.load(run)
    assert [(f.id, f.title) for f in outcome.findings] == [
        ("F1", "risk" if dismissed else "Risk worded differently"),
        ("F2", "New problem"),
    ]
    prior = outcome.get("F1")
    assert not prior.new and prior.turns[-1].run == run.id
    assert "matches" in script.prompts[-1]
    assert "F1" not in script.prompts[0] and "accepted tradeoff" not in script.prompts[0]
    assert records.Ledger(run).data["calls"]["claims-reader"]["value"][0]["same_as"] is None
    if dismissed:
        assert "accepted tradeoff" in script.prompts[-1]
        assert prior.status == "dismissed" and prior.dismissal.note == "accepted tradeoff"
        assert prior.objections[-1].text == "Risk worded differently"
    else:
        assert prior.status == "open"


def test_prior_links_reject_another_participants_claim(project):
    spec = REVIEW.replace("exchange:", "  peer: {tool: claude}\nexchange:")
    path, first = original(project, spec)
    fd.dismiss(first, "F1", "private reason")
    run = prepare(project, spec, material=[path], prior=first.id)
    seen = []

    def ask(request, cancel):
        peer = "Role peer " in request.prompt
        if peer:
            seen.append(request.prompt)
        return Responses(
            '[{"title":"foreign","same_as":"F1","severity":"blocker"}]' if peer else "[]"
        )(request, cancel)

    assert runner.execute(run, ask=ask)["status"] == "partial"
    assert len(seen) == 2 and all(
        "private reason" not in prompt and "prior-findings" not in prompt for prompt in seen
    )
    assert not fd.load(run).get("F1").objections


def test_failed_fresh_review_cannot_clear_a_blocker(project):
    spec = REVIEW.replace("exchange:", "  peer: {tool: claude}\nexchange:").replace(
        "independent", "independent, visibility: shared"
    )
    path, first = original(project, spec)
    path.write_text("check every access request")
    run = prepare(project, spec, material=[path], prior=first.id)
    reader = Responses("bad", "bad")
    other = Responses(
        "[]", '{"F1":{"verdict":"fixed","reason":"verified","text":"check every access request"}}'
    )
    assert runner.execute(run, ask=ByRole(reader=reader, peer=other))["status"] == "partial"
    assert all("F1" not in prompt for prompt in reader.prompts)
    retained = fd.load(run).get("F1")
    assert retained.status == "open" and retained.evidence is None


@pytest.mark.parametrize("requirement", ["claims_before_history", "explicit_matches"])
def test_older_recheck_requires_a_new_approval(project, requirement):
    from conftest import fake_preflight

    from comitia import store

    path, first = original(project)
    run = prepare(project, REVIEW, material=[path], prior=first.id)
    p, inputs = records.verify(run)
    assert inputs.prior_evidence.pop(requirement) is True
    p.inputs_sha = store.sha256(inputs.model_dump_json().encode())
    p.plan_id = plan._hash(p)
    check = plan.recheck(p, inputs, preflight=fake_preflight, resuming=True)
    assert "Approved inputs changed" in check.refusals


def test_failed_matching_preserves_dismissal_and_marks_possible_repeat(project):
    path, first = original(project)
    fd.dismiss(first, "F1", "by design")
    second = prepare(project, REVIEW, material=[path], prior=first.id)
    script = Responses(
        '[{"title":"Risk in different words","severity":"blocker"}]', "invalid", "invalid"
    )
    assert runner.execute(second, ask=script)["status"] == "partial"
    result = fd.load(second)
    assert result.get("F1").status == "dismissed"
    assert result.get("F2").status == "open"
    assert "Prior matching failed" in result.get("F2").remarks[0]


def test_omitted_match_list_cannot_silently_republish_dismissal(project):
    path, first = original(project)
    fd.dismiss(first, "F1", "intentional")
    run = prepare(project, REVIEW, material=[path], prior=first.id)
    omitted = '{"F1":{"verdict":"open","reason":"still applies"}}'
    script = Responses('[{"title":"Reworded risk","severity":"blocker"}]', omitted, omitted)
    assert runner.execute(run, ask=script)["status"] == "partial"
    assert fd.load(run).get("F1").status == "dismissed"
    assert "Prior matching failed" in fd.load(run).get("F2").remarks[0]


def test_resume_uses_bound_annotations_and_captured_material(project):
    import threading

    from conftest import fake_preflight

    from comitia import service

    path, first = original(project)
    fd.note(first, "F1", "original note")
    run = prepare(project, REVIEW, material=[path], prior=first.id)
    cancel = threading.Event()
    cancel.set()
    assert runner.execute(run, ask=Responses(), cancel=cancel)["status"] == "stopped"
    fd.note(first, "F1", "added later")
    fd.dismiss(first, "F1", "later dismissal")
    with first.author.open("ab") as log:
        log.write(b'{"text":"broken \xc3')
    assert fd.note(first, "F1", "after recovery").notes[-1].text == "after recovery"
    path.write_text("changed")
    assert not service.preview_resume(run)["refusals"]
    service.resume(run, lambda _: "user")
    service.revalidate(run, fake_preflight)
    script = Responses("[]", '{"F1":{"verdict":"open","reason":"unchanged"}}')
    assert runner.execute(run, ask=script)["status"] == "done"
    assert "original note" in script.prompts[-1] and "added later" not in script.prompts[-1]
    assert "later dismissal" not in script.prompts[-1]
    assert fd.load(run).get("F1").status == "dismissed"
    child = prepare(project, REVIEW, material=[path], prior="last")
    captured = records.verify(child)[1].prior_evidence
    assert captured["outcome"]["findings"][0]["status"] == "dismissed"


def test_families_and_remarks_are_scoped_to_their_claims(project):
    path, first = original(project)
    assert fd.load(first).get("F1").families == ["anthropic"]
    second = prepare(project, REVIEW, material=[path], prior=first.id)
    assert (
        runner.execute(
            second, ask=Responses('[{"title":"new","severity":"advice"}]', "invalid", "invalid")
        )["status"]
        == "partial"
    )
    assert fd.load(second).get("F2").remarks
    third = prepare(project, REVIEW, material=[path], prior=second.id)
    votes = {
        "F1": {"verdict": "open", "reason": "still", "matches": [1]},
        "F2": {"verdict": "open", "reason": "still", "matches": []},
    }
    assert runner.execute(third, ask=Responses(CLAIM, json.dumps(votes)))["status"] == "done"
    assert not fd.load(third).get("F2").remarks
    assert any(
        entry.run == second.id and "Prior matching failed" in (entry.note or "")
        for entry in fd.load(third).get("F2").history
    )
    assert "Prior matching failed" not in third.report_md.read_text()
    assert fd.load(third).get("F1").families == ["anthropic"]
    assert fd.load(second).get("F2").remarks


def test_repeated_matching_failure_keeps_duplicate_warning(project):
    path, first = original(project)
    bad = Responses('[{"title":"new","severity":"advice"}]', "invalid", "invalid")
    second = prepare(project, REVIEW, material=[path], prior=first.id)
    assert runner.execute(second, ask=bad)["status"] == "partial"
    third = prepare(project, REVIEW, material=[path], prior=second.id)
    assert runner.execute(third, ask=Responses("[]", "invalid", "invalid"))["status"] == "partial"
    assert "Prior matching failed" in fd.load(third).get("F2").remarks[0]


def test_vote_without_matching_does_not_clear_duplicate_warning(project):
    path, first = original(project)
    second = prepare(project, REVIEW, material=[path], prior=first.id)
    bad = Responses('[{"title":"new","severity":"advice"}]', "invalid", "invalid")
    assert runner.execute(second, ask=bad)["status"] == "partial"
    third = prepare(project, REVIEW, material=[path], prior=second.id)
    votes = {key: {"verdict": "open", "reason": "still"} for key in ("F1", "F2")}
    assert runner.execute(third, ask=Responses("[]", json.dumps(votes)))["status"] == "done"
    assert "Prior matching failed" in fd.load(third).get("F2").remarks[0]


@pytest.mark.parametrize("suffix", ["yml", "yaml"])
def test_catalog_path_matches_name_for_recheck_and_browser(project, suffix):
    from conftest import fake_preflight

    from comitia import engine, service, web

    ref = f"recipes/sample.{suffix}"
    file = project.write(ref, REVIEW)

    def check(name, prior=None):
        return service.check(
            project.root,
            name,
            service.load(project.root, name),
            [project.root / "PRD.md"],
            prior=prior,
            preflight=fake_preflight,
        )

    p, i = check(str(file))
    assert p.recipe == "sample" and p.plan_id == check(ref)[0].plan_id == check("sample")[0].plan_id
    run = engine.prepare(project.root, p, i)
    assert runner.execute(run, ask=Responses(CLAIM))["status"] == "done"
    assert check("sample", "last")[0].prior == run.id
    assert check(ref, "last")[0].prior == run.id
    browser = web.Service(project.root, can_approve=False, preflight=fake_preflight)
    assert browser.run(str(run.id))["repeat"]["recipe"] == "sample"
    external = project.write("other/sample.yml", REVIEW)
    with pytest.raises(plan.PlanError, match="No compatible earlier"):
        check(str(external), "last")


def test_shadowed_recipe_cannot_supply_a_different_catalog_entry(project):
    from conftest import fake_preflight

    from comitia import engine, service, web

    shadow = project.write("recipes/sample.yaml", REVIEW)

    def check(name, prior=None):
        return service.check(
            project.root,
            name,
            service.load(project.root, name),
            [project.root / "PRD.md"],
            prior=prior,
            preflight=fake_preflight,
        )

    p, i = check(str(shadow))
    assert p.recipe == "sample" and p.recipe_file == "sample.yaml"
    run = engine.prepare(project.root, p, i)
    assert runner.execute(run, ask=Responses(CLAIM))["status"] == "done"
    assert check("sample", "last")[0].prior == run.id
    project.write("recipes/sample.yml", REVIEW)
    assert check("recipes/sample.yaml", "last")[0].prior == run.id
    assert not plan.recheck(p, i, preflight=fake_preflight).refusals
    with pytest.raises(plan.PlanError, match="No compatible earlier"):
        check("sample", "last")
    assert web.Service(project.root, can_approve=False).run(str(run.id))["repeat"] is None
    assert check("recipes/../recipes/sample.yml")[0].recipe == "sample"


def test_matched_claim_uses_current_evidence_for_reporting_and_delivery(project):
    from comitia import posting

    path = project.root / "PRD.md"

    def claim(month):
        path.write_text(f"Release before {month}")
        return json.dumps(
            [
                dict(
                    title="Release gate",
                    severity="blocker" if month == "May" else "advice",
                    detail=f"Gate is {month}",
                    quote=path.read_text(),
                )
            ]
        )

    before = claim("May")
    first = prepare(project, REVIEW, material=[path])
    assert runner.execute(first, ask=Responses(before))["status"] == "done"
    after = claim("September")
    second = prepare(project, REVIEW, material=[path], prior=first.id)
    vote = '{"F1":{"verdict":"open","reason":"same problem","matches":[1]}}'
    assert runner.execute(second, ask=Responses(after, vote))["status"] == "done"
    finding = fd.load(second).get("F1")
    assert finding.quotes == ["Release before September"] and finding.first_run == first.id
    assert fd.load(first).get("F1").quotes == ["Release before May"]
    body = posting.compose(project.root, second).body
    assert "Gate is September" in body and "Gate is May" not in body
    assert finding.severity == "advice"
    path.write_text("Release after testing.")
    third = prepare(project, REVIEW, material=[path], prior=second.id)
    vote = json.dumps(
        {
            "F1": dict(
                verdict="fixed", reason="removed", kind="deletion", text="Release before September"
            )
        }
    )
    assert runner.execute(third, ask=Responses("[]", vote))["status"] == "done"
    assert fd.load(third).get("F1").status == "resolved"


def test_prior_last_matches_a_pre_upgrade_explicit_uppercase_path(project):
    from conftest import fake_preflight

    from comitia import service

    ref = "recipes/Sample.YML"
    project.write(ref, REVIEW)
    path = project.root / "PRD.md"
    earlier = prepare(project, REVIEW, material=[path], catalog=(ref, None))
    assert runner.execute(earlier, ask=Responses(CLAIM))["status"] == "done"
    current, _ = service.check(
        project.root,
        ref,
        service.load(project.root, ref),
        [path],
        prior="last",
        preflight=fake_preflight,
    )
    assert current.prior == earlier.id


@pytest.mark.parametrize("prior", ["last", "id"])
def test_new_tool_rechecks_repeated_short_evidence_and_records_file(project, prior):
    paths = [project.write("first.md", "x"), project.write("second.md", "y")]
    first = prepare(project, REVIEW, material=paths)
    assert runner.execute(first, ask=Responses(CLAIM))["status"] == "done"
    paths[1].write_text("x")
    updated = REVIEW.replace("tool: claude", "tool: codex")
    ref = first.id if prior == "id" else prior
    second = prepare(project, updated, material=paths, prior=ref)
    assert records.verify_plan(second).seat("reader").tool == "codex"
    vote = {"F1": {"verdict": "fixed", "reason": "changed", "text": "x"}}
    assert runner.execute(second, ask=Responses("[]", json.dumps(vote)))["status"] == "done"
    finding = fd.load(second).get("F1")
    assert finding.status == "resolved" and finding.evidence.file == "second.md"
    assert finding.evidence.turn.participant == "reader"


def test_author_can_close_a_finding_without_fabricating_evidence(project):
    from typer.testing import CliRunner

    from comitia import commands

    path, first = original(project)
    result = CliRunner().invoke(
        commands.app, ["close", "F1", "--note", "covered elsewhere", "--run", str(first.id)]
    )
    assert result.exit_code == 0, result.output
    assert fd.load(first).get("F1").closure.text == "covered elsewhere"
    second = prepare(project, REVIEW, material=[path], prior="last")
    assert runner.execute(second, ask=Responses("[]"))["status"] == "done"
    finding = fd.load(second).get("F1")
    assert finding.status == "resolved" and finding.evidence is None
    assert finding.closure.text == "covered elsewhere"
    assert "Closed by author" in second.report_md.read_text()


def test_pending_human_judgment_from_before_file_hints_still_matches(project):
    from test_synthesis import reply

    spec = REVIEW.replace("tool: claude", "human: true")
    docs = [project.root / "PRD.md"]
    first = prepare(project, spec, material=docs)
    assert runner.execute(first)["status"] == "waiting"
    reply(first, json.loads(CLAIM))
    assert runner.execute(first)["status"] == "done"
    second = prepare(project, spec, material=docs, prior=first.id)
    assert runner.execute(second)["status"] == "waiting"
    reply(second, [])
    assert runner.execute(second)["status"] == "waiting"
    ledger = records.Ledger(second)
    pending = ledger.data["pending"]
    assert pending["key"] == "judge-reader"
    pending["prompt"] = pending["prompt"].replace(", file: optional source name", "")
    ledger.save()
    reply(second, {"F1": {"verdict": "open", "reason": "still present"}})
    assert runner.execute(second)["status"] == "done"
