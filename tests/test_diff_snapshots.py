from conftest import fake_preflight
from test_binding import DIRECT
from test_claims import CLAIM, REVIEW
from test_runner import Responses, prepare

from comitia import diffs, runner, service


def test_another_check_preserves_resume_and_recheck(project, monkeypatch):
    text = "original"
    monkeypatch.setattr(diffs, "_capture", lambda *args: text)
    old = diffs.from_range(project.root, "feature/a")
    assert diffs.from_range(project.root, "feature/a") == old
    assert diffs.label(str(old)) == "diff feature_a"
    assert diffs.from_range(project.root, "feature_a") != old
    paused = prepare(project, DIRECT.replace("tool: claude", "human: true"), material=[old])
    runner.execute(paused, ask=Responses())
    first = prepare(project, REVIEW, material=[old])
    runner.execute(first, ask=Responses(CLAIM))
    text = "updated"
    new = diffs.from_range(project.root, "feature/a")
    assert new != old and old.read_text() == "original"
    assert diffs.source(project.root, old) == diffs.source(project.root, new)
    pending = runner.report(paused)["pending"]
    service.resume(
        paused,
        lambda _: "user",
        request_id=pending["id"],
        role="reader",
        reply="ok",
        preflight=fake_preflight,
    )
    assert runner.execute(paused, ask=Responses())["status"] == "done"
    prepare(project, REVIEW, material=[new], prior=first.id)


def test_diff_origin_survives_a_symlinked_home(project, monkeypatch):
    from comitia import store

    alias = project.root.parent / "store-link"
    alias.symlink_to(project.home, target_is_directory=True)
    monkeypatch.setenv(store.HOME_ENV, str(alias))
    monkeypatch.setattr(diffs, "_capture", lambda *args: "diff text")
    old = diffs.from_range(project.root, "HEAD")
    first = prepare(project, REVIEW, material=[old])
    runner.execute(first, ask=Responses(CLAIM))
    monkeypatch.setattr(diffs, "_capture", lambda *args: "new diff")
    new = diffs.from_range(project.root, "HEAD")
    prepare(project, REVIEW, material=[new], prior=first.id)
