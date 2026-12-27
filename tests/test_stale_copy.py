import pytest
from test_posting import reviewed  # noqa: F401

from comitia import diffs, web


@pytest.mark.usefixtures("reviewed")
def test_copy_after_head_moves_without_allowing_post(project, monkeypatch):
    page = web.Service(project.root, can_approve=True)
    monkeypatch.setattr(
        diffs, "revision", lambda *args: {"pr": 12, "repo": "github.com/acme/app", "head": "b" * 40}
    )
    payload = {"findings": ["F2"]}
    shown = page.post_preview("1", payload)
    assert shown["pr"] is None and not shown["can_approve"]
    assert "F2" in shown["markdown"] and "F1" not in shown["markdown"]
    assert "revision changed" in shown["warnings"][0]
    with pytest.raises(web.ApiError, match="revision changed"):
        page.post("1", {**payload, "digest": shown["digest"]})
