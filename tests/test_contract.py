from pathlib import Path

import pytest

from comitia.contract import Output, parse, render, validate_fields

BASE = """participants:
  reader: {tool: claude}
  chair: {human: true}
exchange: {type: consultation}
lead: {participant: chair, authority: decide}
outputs:
  result: {type: decision, source: lead}
"""


def test_explicit_roles_and_primary():
    spec = parse(BASE)
    assert spec.primary == "result" and spec.lead_id == "chair"
    assert parse(render(spec)) == spec
    assert parse(BASE.replace("human: true", "tool: claude")).lead_id == "chair"
    design = Path(__file__).resolve().parents[1] / "docs/recipes.md"
    sample = design.read_text().split("```yaml")[1].split("```")[0]
    assert parse(render(parse(sample))) == parse(sample)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("decide", "moderate"),
        ("consultation", "independent"),
        ("chair,", "missing,"),
        ("source: lead", "source: participants"),
        ("type: decision, source: lead", "type: summary, source: synthesizer"),
        ("outputs:", "extra: 1\noutputs:"),
        ("outputs:", "outputs: {}\noutputs:"),
        ("outputs:", "synthesizer: {tool: claude}\noutputs:"),
        ("outputs:", "outputs:\n  log: {type: transcript, source: exchange}"),
        ("outputs:", "outputs:\n  result: {type: transcript, source: exchange}"),
        ("outputs:\n  result: {type: decision, source: lead}", "outputs: {}"),
    ],
)
def test_refused(old, new):
    with pytest.raises(ValueError):
        parse(BASE.replace(old, new))


def test_shapes():
    with pytest.raises(ValueError):
        validate_fields({"age": "integer"}, {"age": True})
    for kind, source, value in [
        ("decision", "lead", None),
        ("summary", "synthesizer", ""),
        ("responses", "participants", {}),
    ]:
        with pytest.raises(ValueError):
            Output(type=kind, source=source).validate_value(value)
    with pytest.raises(ValueError):
        Output(type="custom", source="synthesizer", fields={"age": "number"}).validate_value({})


def test_reject_malformed_records():
    with pytest.raises(ValueError):
        Output(type="aggregate", source="exchange").validate_value({"count": "bad"})
    with pytest.raises(ValueError):
        Output(type="responses", source="participants").validate_value([None])


def test_exchange_type_and_reserved_synthesizer_id():
    from comitia.contract import Participant, Synthesizer

    recipe = parse(BASE)
    assert recipe.exchange.type == "consultation"
    assert isinstance(recipe.participants["chair"], Participant)
    assert "preset:" not in render(recipe)
    with pytest.raises(ValueError, match="preset"):
        parse(BASE.replace("type: consultation", "preset: consultation"))
    with pytest.raises(ValueError, match="reserved"):
        parse(BASE.replace("reader:", "synthesizer:"))
    custom = parse(
        BASE.replace("outputs:", "synthesizer: {human: true, inputs: [verdict]}\noutputs:").replace(
            "type: decision, source: lead", "type: summary, source: synthesizer"
        )
    )
    assert isinstance(custom.synthesizer, Synthesizer)
