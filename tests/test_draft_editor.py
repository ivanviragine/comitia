from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from test_binding import DIRECT

from comitia import contract, recipe, web


def test_compare_and_save(project):
    original = project.write("recipes/notes.yaml", "# Preserve me\n" + DIRECT.rstrip())
    page = web.Service(project.root, can_approve=False)
    read = page.recipe("notes")
    with pytest.raises(web.ApiError):
        page.save_recipe("notes", {"text": DIRECT})

    def update(n):
        try:
            service = web.Service(project.root, can_approve=False)
            return service.save_recipe(
                "notes", {"text": f"# {n}\n" + DIRECT, "expected_revision": read["revision"]}
            )["revision"]
        except web.ApiError as exc:
            assert exc.status == 409
            return None

    with ThreadPoolExecutor(2) as pool:
        winners = [r for r in pool.map(update, range(2)) if r]
    assert winners == [page.recipe("notes")["revision"]]
    original.write_text("# outside\n" + DIRECT)
    with pytest.raises(web.ApiError):
        page.delete_recipe("notes", {"expected_revision": winners[0]})
    assert update(3) is None
    original.unlink()
    assert update(4) is None and not original.exists()


def test_symlinks_and_shadowing(project, tmp_path):
    service = web.Service(project.root, can_approve=True)
    with pytest.raises(web.ApiError, match="shadow"):
        service.save_recipe("brief", {"new": True, "text": DIRECT})
    target = project.root / "recipes" / "brief.yml"
    target.parent.mkdir(exist_ok=True)
    target.symlink_to(project.root / "PRD.md")
    with pytest.raises(web.ApiError):
        service.recipe("brief")
    with pytest.raises(web.ApiError):
        service.save_recipe("brief", {"text": DIRECT, "shadow": True})
    assert target.is_symlink()
    target.unlink()
    target.parent.rename(project.root / "elsewhere")
    target.parent.symlink_to(project.root / "elsewhere", target_is_directory=True)
    with pytest.raises(web.ApiError) as error:
        service.delete_recipe("brief", {"expected_revision": "stale"})
    assert error.value.status == 400


@pytest.mark.parametrize(
    "text",
    list(recipe.builtins().values())
    + [
        path.read_text()
        for path in (Path(__file__).resolve().parents[1] / "docs/examples").glob("*.yml")
    ],
)
def test_form_does_not_change_semantics(project, text):
    page = web.Service(project.root, can_approve=False)
    decoded = page.validate({"text": text})
    assert not decoded["error"]
    result = page.validate({"recipe": decoded["recipe"], "original": text})
    assert not result["error"]
    before, after = contract.parse(text), contract.parse(result["text"])
    assert before == after and list(before.roles) == list(after.roles)


def test_invalid_form_diff_and_edit_errors(project):
    page = web.Service(project.root, can_approve=False)
    checked = page.validate({"recipe": {}, "original": "# comment\n"})
    assert checked["error"] and "-# comment" in checked["diff"]
    with pytest.raises(web.ApiError) as name:
        page.save_recipe("../other", {"text": DIRECT})
    assert name.value.status == 400
    page.save_recipe("fresh", {"text": DIRECT, "new": True})
    assert (project.root / "recipes/fresh.yml").stat().st_mode & 0o077 == 0
    path = project.write("recipes/mine.yml", DIRECT)
    path.chmod(0o640)
    old = page.recipe("mine")
    saved = page.save_recipe(
        "mine", {"expected_revision": old["revision"], "text": "# saved\n" + DIRECT}
    )
    assert path.stat().st_mode & 0o777 == 0o640
    assert saved["revision"] == page.recipe("mine")["revision"]
    path.write_bytes(b"\xff\xff")
    with pytest.raises(web.ApiError) as bad:
        page.save_recipe("mine", {"text": DIRECT, "expected_revision": saved["revision"]})
    assert bad.value.status == 400 and path.read_bytes() == b"\xff\xff"


def test_invalid_recipes_directory_is_a_client_error(project):
    page = web.Service(project.root, can_approve=False)
    (project.root / "recipes").rename(project.root / "original-recipes")
    (project.root / "recipes").write_text("existing file")
    with pytest.raises(web.ApiError) as blocked:
        page.save_recipe("test", {"text": DIRECT})
    assert blocked.value.status == 400
    assert (project.root / "recipes").read_text() == "existing file"


def test_project_can_skip_tool_probes(project, monkeypatch):
    from comitia import catalog

    page = web.Service(project.root, can_approve=True)
    probes = []
    monkeypatch.setattr(
        catalog, "tools", lambda *args, **kwargs: probes.append(True) or [{"id": "demo"}]
    )
    assert page.project(include_tools=False)["tools"] == [] and not probes
    assert page.project()["tools"] == [{"id": "demo"}] and len(probes) == 1


def test_editor_error_location(project):
    page = web.Service(project.root, can_approve=False)
    form = page.validate({"text": DIRECT})["recipe"]
    form["exchange"]["minimum"] = 0
    invalid = page.validate({"recipe": form})
    assert invalid["location"] == ("exchange", "minimum") and invalid["error"]


def test_approval_uses_checked_bytes(project):
    from conftest import fake_preflight

    from comitia import service

    page = web.Service(
        project.root,
        can_approve=True,
        preflight=fake_preflight,
        spawn=lambda _: pytest.fail("no launch"),
    )
    stamp = page.save_recipe("draft", {"text": DIRECT})["revision"]
    request = dict(recipe="draft", origin="project", goal="Check", expected_revision=stamp)
    shown = page.check(request)
    cli, _ = service.check(
        project.root, "draft", contract.parse(DIRECT), [], goal="Check", preflight=fake_preflight
    )
    assert shown["plan"]["plan_id"] == cli.plan_id
    path = project.root / "recipes" / "draft.yml"
    path.write_text("# Edited outside the page\n" + DIRECT)
    with pytest.raises(web.ApiError, match="changed"):
        page.check(request)
    with pytest.raises(web.ApiError, match="changed"):
        page.start({**request, "plan_id": cli.plan_id})
    path.unlink()
    with pytest.raises(web.ApiError, match="removed"):
        page.check(request)
    assert page.runs() == {"runs": []}


def test_validated_flow_for_all_exchanges(project):
    service = web.Service(project.root, can_approve=False)
    examples = Path(__file__).resolve().parents[1] / "docs/examples"
    seen = set()
    for text in [*recipe.builtins().values(), *(p.read_text() for p in examples.glob("*.yml"))]:
        checked = service.validate({"text": text})
        spec = contract.parse(text)
        steps = checked["flow"]
        assert steps[0]["target"] == "participants"
        exchange = next(s for s in steps if s["target"] == "exchange")
        assert spec.exchange.visibility in exchange["detail"]
        assert exchange["title"] == spec.exchange.type
        seen.add(exchange["title"])
        assert [s["title"] for s in steps if s["target"] == "outputs"] == [
            name + (" ★" if name == spec.primary else "") for name in spec.outputs
        ]
    assert seen == {
        "independent",
        "panel",
        "consultation",
        "discussion",
        "debate",
        "delphi",
        "critique",
    }
    private = (
        (examples / "chair-summary.yml").read_text().replace("[goal, verdict]", "[shared_turns]")
    )
    steps = service.validate({"text": private})["flow"]
    synth = next(step for step in steps if step["target"] == "synthesizer")
    assert "Unavailable to this writer · shared_turns" in synth["detail"]
    assert "No selected evidence" in synth["detail"]


def test_removed_shadow_never_falls_back_during_check(project):
    service = web.Service(project.root, can_approve=False)
    stamp = service.save_recipe("brief", {"text": DIRECT, "shadow": True})["revision"]
    service.delete_recipe("brief", {"expected_revision": stamp})
    with pytest.raises(web.ApiError, match="removed") as error:
        service.check({"recipe": "brief", "expected_revision": stamp, "goal": "Test"})
    assert error.value.status == 409


@pytest.mark.parametrize("update", ["# web\n" + DIRECT, None])
def test_external_writer_before_claim_keeps_its_new_revision(project, monkeypatch, update):
    from comitia.web import drafts

    original = project.write("recipes/notes.yml", DIRECT)
    newer = "# external\n" + DIRECT
    owner, method = (drafts.os, "rename") if update is None else (drafts._Directory, "swap")
    rename = getattr(owner, method)

    def interleave(*args, **kwargs):
        if original.read_text() == DIRECT:
            original.write_text(newer)
        return rename(*args, **kwargs)

    monkeypatch.setattr(owner, method, interleave)
    with pytest.raises(drafts.Conflict):
        drafts.edit(project.root, "notes", {"expected_revision": drafts.revision(DIRECT)}, update)
    assert original.read_text() == newer


def test_external_writer_after_claim_never_gets_replaced(project, monkeypatch):
    from comitia.web import drafts

    original = project.write("recipes/notes.yml", DIRECT)
    newer = "# external\n" + DIRECT
    swap = drafts._Directory.swap

    def interleave(directory, source, target):
        assert original.read_text() == DIRECT
        saved = swap(directory, source, target)
        assert original.read_text() == "# web\n" + DIRECT
        original.write_text(newer)
        return saved

    monkeypatch.setattr(drafts._Directory, "swap", interleave)
    drafts.edit(
        project.root, "notes", {"expected_revision": drafts.revision(DIRECT)}, "# web\n" + DIRECT
    )
    assert original.read_text() == newer


def test_interruption_never_removes_live_recipe(project, monkeypatch):
    from comitia.web import drafts

    original = project.write("recipes/notes.yml", DIRECT)
    swap = drafts._Directory.swap

    def interrupt(directory, source, target):
        swap(directory, source, target)
        assert original.read_text() == "# web\n" + DIRECT
        raise InterruptedError

    monkeypatch.setattr(drafts._Directory, "swap", interrupt)
    with pytest.raises(InterruptedError):
        drafts.edit(
            project.root,
            "notes",
            {"expected_revision": drafts.revision(DIRECT)},
            "# web\n" + DIRECT,
        )
    assert original.is_file()
    [backup] = original.parent.glob(".notes.yml.*.saved")
    assert backup.read_text() == DIRECT


@pytest.mark.parametrize("updates", [[b"\xff"], [b"second", b"third"]])
def test_interleaved_writes_during_rollback(project, monkeypatch, updates):
    from comitia.web import drafts

    original = project.write("recipes/notes.yml", DIRECT)
    swap = drafts._Directory.swap
    pending = iter(updates)

    def interleave(directory, source, target):
        if (data := next(pending, None)) is not None:
            original.write_bytes(data)
        return swap(directory, source, target)

    monkeypatch.setattr(drafts._Directory, "swap", interleave)
    with pytest.raises(drafts.Conflict):
        drafts.edit(
            project.root,
            "notes",
            {"expected_revision": drafts.revision(DIRECT)},
            "# edit\n" + DIRECT,
        )
    assert original.read_bytes() == updates[-1]
    backups = list(original.parent.glob(".notes.yml.*.saved"))
    assert [file.read_bytes() for file in backups] == updates[:-1]


@pytest.mark.parametrize("racing", [True, False])
def test_save_without_hard_links_never_overwrites_an_external_save(project, monkeypatch, racing):
    import errno
    import sys

    from comitia.web import drafts

    if sys.platform not in {"linux", "darwin"}:
        pytest.skip("Requires POSIX exclusive rename")
    target = project.root / "recipes" / "fresh.yml"
    page = web.Service(project.root, can_approve=False)

    def unsupported(*args, **kwargs):
        if racing:
            target.write_text("# external\n" + DIRECT)
        raise OSError(errno.ENOTSUP, "links unavailable")

    monkeypatch.setattr(drafts.os, "link", unsupported)
    if racing:
        with pytest.raises(web.ApiError) as error:
            page.save_recipe("fresh", {"text": DIRECT})
        assert error.value.status == 409
        assert target.read_text() == "# external\n" + DIRECT
    else:
        page.save_recipe("fresh", {"text": DIRECT})
        assert target.read_text() == DIRECT
    assert not list(target.parent.glob(".*.saved"))


def test_save_reports_missing_filesystem_features(project, monkeypatch):
    import errno
    import sys

    from comitia.web import drafts

    if sys.platform == "win32":
        pytest.skip("Windows uses rename directly")

    def unsupported(*args, **kwargs):
        raise OSError(errno.ENOTSUP, "unsupported")

    monkeypatch.setattr(drafts.os, "link", unsupported)
    monkeypatch.setattr(drafts._Directory, "_rename", unsupported)
    with pytest.raises(web.ApiError, match="hard links or exclusive rename support"):
        web.Service(project.root, can_approve=False).save_recipe("fresh", {"text": DIRECT})
    assert not (project.root / "recipes/fresh.yml").exists()


@pytest.mark.parametrize("reason", ["ENOSYS", "EINVAL", "ENOTSUP", "EOPNOTSUPP"])
def test_unavailable_exchange_preserves_original(project, monkeypatch, reason):
    import errno
    import sys

    from comitia.web import drafts

    if sys.platform == "win32":
        pytest.skip("POSIX exchange flags")
    page = web.Service(project.root, can_approve=False)
    file = project.write("recipes/notes.yml", DIRECT)
    before = set(file.parent.iterdir())

    def unsupported(*args, exclusive):
        assert not exclusive
        raise OSError(getattr(errno, reason), "exchange unavailable")

    monkeypatch.setattr(drafts._Directory, "_rename", unsupported)
    with pytest.raises(web.ApiError, match="Save a copy") as error:
        page.save_recipe(
            "notes", {"expected_revision": drafts.revision(DIRECT), "text": "# changed\n" + DIRECT}
        )
    assert error.value.status == 400
    assert file.read_text() == DIRECT and before == set(file.parent.iterdir())
    page.save_recipe("copy", {"new": True, "text": DIRECT})


def test_linked_folder_keeps_builtins_separate_from_overrides(project):
    from conftest import fake_preflight

    from comitia.web import drafts

    page = web.Service(project.root, can_approve=False, preflight=fake_preflight)
    name = "second-opinion"
    original = page.recipe(name)
    project.write(f"recipes/{name}.yml", DIRECT)
    override = page.recipe(name)
    assert override["source"] == "project"
    folder = project.root / "recipes"
    elsewhere = folder.rename(project.root.parent / "linked")
    folder.symlink_to(elsewhere, target_is_directory=True)
    catalog = page.recipes()
    assert "linked" in catalog["warning"]
    assert {r["name"] for r in catalog["recipes"]} == set(recipe.builtins())
    assert page.recipe(name) == original
    payload = {"recipe": name, "goal": "test", "origin": "builtin"}
    checked = page.check(payload)["plan"]
    assert not checked.get("recipe_file") and not checked["refusals"]
    with pytest.raises(web.ApiError, match="source changed"):
        page.check(dict(payload, origin="project"))
    with pytest.raises(web.ApiError, match="removed"):
        page.check(dict(payload, expected_revision=override["revision"]))
    with pytest.raises(web.ApiError, match="linked"):
        page.recipe("review")
    with pytest.raises(web.ApiError):
        page.save_recipe("new", {"new": True, "text": DIRECT})
    with pytest.raises(web.ApiError):
        page.delete_recipe(name, {"expected_revision": drafts.revision(DIRECT)})
    assert not (elsewhere / "new.yml").exists()
    assert (elsewhere / f"{name}.yml").read_text() == DIRECT
