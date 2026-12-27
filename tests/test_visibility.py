from comitia import contract
from comitia.visibility import project, row, synthesizer_view


def test_no_bleed_between_reader_and_synthesizer():
    records = [
        row("a", "critic", "shared_turns", "SECRET", audience=["lead", "critic"]),
        row("b", "other", "shared_turns", "allowed"),
        row("c", "host", "material", "EXCLUDED"),
    ]
    assert "SECRET" not in str(project(records, "owner"))
    assert "SECRET" not in str(project(records, "other"))
    assert "SECRET" in str(project(records, "lead"))
    spec = contract.parse("""participants:
  critic: {tool: claude}
exchange: {type: independent}
synthesizer: {tool: claude}
outputs:
  result: {source: synthesizer, type: summary}
""")
    assert [r["value"] for r in synthesizer_view(spec, records)] == ["allowed"]


def test_empty_responses():
    from test_binding import DIRECT

    from comitia.visibility import direct

    assert direct(contract.parse(DIRECT), [])["views"]["status"] == "missing"
