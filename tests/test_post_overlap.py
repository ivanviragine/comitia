import pytest
from test_posting import reviewed  # noqa: F401

from comitia import posting, records, store


@pytest.mark.usefixtures("reviewed")
def test_overlap_and_explicit_recovery(project, monkeypatch):
    root = project.root
    folder = store.find_run(root, 1)

    def timeout(*args):
        raise posting.PostError("timeout")

    monkeypatch.setattr(posting, "_gh", timeout)
    both = posting.compose(root, folder)
    one = posting.compose(root, folder, ["F1"])
    with pytest.raises(posting.PostError, match="timeout"):
        posting.send(root, folder, both, approved_via="user")
    (warning,) = posting.compose(root, folder, ["F1"]).warnings
    assert "mark-undelivered" in warning
    with pytest.raises(posting.PostError, match="Already attempted"):
        posting.send(root, folder, one, approved_via="user")
    token = records.Ledger(folder).data["delivery"][both.digest]["attempt"]
    with pytest.raises(posting.PostError):
        posting.mark_undelivered(folder, token, approved_via="")
    posting.mark_undelivered(folder, token, approved_via="user")
    assert not posting.compose(root, folder, ["F1"]).warnings
    with pytest.raises(posting.PostError, match="timeout"):
        posting.send(root, folder, both, approved_via="user")
    with pytest.raises(posting.PostError, match="No such"):
        posting.mark_undelivered(folder, token, approved_via="user")
