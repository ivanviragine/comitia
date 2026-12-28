import os
import stat

import pytest
from conftest import Project

from comitia import diffs, store


@pytest.mark.skipif(os.name != "posix", reason="checks Unix directory permissions")
@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("writer", ["run", "diff", "plan"])
def test_review_store_writes_keep_new_and_existing_data_private(
    project: Project, monkeypatch: pytest.MonkeyPatch, existing: bool, writer: str
) -> None:
    folder = store.project_store(project.root)
    if existing:
        folder.mkdir(parents=True)
        folder.chmod(0o755)
        (folder / "previous").write_text("saved review data", encoding="utf-8")

    previous_mask = os.umask(0o022)
    try:
        if writer == "run":
            assert store.create_run(project.root).path.is_dir()
        elif writer == "diff":
            monkeypatch.setattr(diffs, "_capture", lambda *_: "review material")
            saved = diffs.from_range(project.root, "HEAD~1")
            assert saved.read_text(encoding="utf-8") == "review material"
        else:
            store.record_shown(project.root, "test-plan")
            assert store.was_shown(project.root, "test-plan")
    finally:
        os.umask(previous_mask)

    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    if existing:
        assert (folder / "previous").read_text(encoding="utf-8") == "saved review data"


@pytest.mark.skipif(os.name != "posix", reason="checks Unix directory permissions")
def test_linked_project_store_is_refused(project, tmp_path):
    target = tmp_path / "other"
    target.mkdir()
    target.chmod(0o755)
    folder = store.project_store(project.root)
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.symlink_to(target)
    with pytest.raises(OSError):
        store.create_run(project.root)
    assert stat.S_IMODE(target.stat().st_mode) == 0o755
    assert not list(target.iterdir())
