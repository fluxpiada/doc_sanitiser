"""test_sanitiser_blocks.py — unit tests for the LLM-pipeline-facing
public API added to sanitiser.py: build_sanitiser, sanitise_text, sanitise_blocks.

Run:
    pytest tests/test_sanitiser_blocks.py -v
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pytest

RULES = Path(__file__).resolve().parent / "fixtures" / "test_rules.yaml"
from doc_sanitiser.engine import build_sanitiser, sanitise_blocks, sanitise_text


@dataclass
class ContentBlock:
    """Shape sanitise_blocks works on (mirrors fo_doc_gen's adapters.base)."""

    type: str
    text: str = ""
    level: int = 0
    headers: list = field(default_factory=list)
    rows: list = field(default_factory=list)
    image_path: str = ""


@pytest.fixture(scope="module")
def sanitiser():
    # Rules-only — avoids a ~500MB spaCy model dependency in unit tests.
    # NER behaviour is covered by the existing test_sanitiser.py end-to-end test.
    return build_sanitiser(RULES, use_ner=False)


def test_sanitise_text_redacts_email(sanitiser):
    # Rules-only fixture (use_ner=False) — BSN moved to a Presidio recognizer
    # and is covered in test_sanitiser_presidio.py. Email stays in the regex
    # pass so it works without a model.
    text = "Contact: jan.bakker@acme.nl en team@example.com."
    out, log = sanitise_text(text, sanitiser)
    assert "jan.bakker@acme.nl" not in out
    assert "team@example.com" not in out
    assert "[REDACTED:EMAIL]" in out
    assert any(e["type"] == "EMAIL" for e in log)


def test_iban_is_not_eaten_by_the_phone_rule(sanitiser):
    """Regression: the rules pass substitutes in file order, and an IBAN ends in a
    phone-shaped run of digits. With PHONE first and unanchored, NL91ABNA0417164300
    was redacted (and logged) as PHONE, so the IBAN rule never saw it."""
    text = "Rekening NL91ABNA0417164300, bereikbaar op 06-12345678."
    out, log = sanitise_text(text, sanitiser)

    assert "[REDACTED:IBAN]" in out
    assert "[REDACTED:PHONE]" in out
    assert "NL91ABNA0417164300" not in out
    assert "06-12345678" not in out

    types = [e["type"] for e in log]
    assert types.count("IBAN") == 1, log
    assert types.count("PHONE") == 1, log
    # The phone hit must be the real number, not a slice of the account number.
    phone = next(e["value"] for e in log if e["type"] == "PHONE")
    assert phone not in "NL91ABNA0417164300", f"PHONE matched inside the IBAN: {phone!r}"


def test_phone_anchors_reject_mid_token_matches(sanitiser):
    """The anchors, independent of rule order: a phone-shaped run glued to other
    alphanumerics is not a phone number."""
    out, log = sanitise_text("Artikelcode X0612345678Y blijft heel.", sanitiser)
    assert "X0612345678Y" in out
    assert not any(e["type"] == "PHONE" for e in log), log


def test_sanitise_text_empty_passthrough(sanitiser):
    out, log = sanitise_text("", sanitiser)
    assert out == ""
    assert log == []


def test_sanitise_blocks_returns_copies_does_not_mutate(sanitiser):
    blocks = [
        ContentBlock(type="paragraph", text="Mail Jan Bakker at jan@acme.nl."),
        ContentBlock(
            type="table",
            headers=["Naam", "Email"],
            rows=[["Maria de Vries", "maria@acme.nl"]],
        ),
    ]
    original_text = blocks[0].text
    original_cell = blocks[1].rows[0][1]

    out, log = sanitise_blocks(blocks, sanitiser)

    # Inputs unchanged
    assert blocks[0].text == original_text
    assert blocks[1].rows[0][1] == original_cell

    # Outputs sanitised
    assert "jan@acme.nl" not in out[0].text
    assert "maria@acme.nl" not in out[1].rows[0][1]
    assert out[1].type == "table"
    assert out[1].headers == ["Naam", "Email"]  # generic header, unredacted

    # Log records every redaction with `where` provenance
    assert log
    assert any("block[0]" in e.get("paragraph", "") for e in log)
    assert any("block[1].row[0]" in e.get("paragraph", "") for e in log)
