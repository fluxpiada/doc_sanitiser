"""test_packaging.py — the package works on its own, with its own rules.

Covers what the extraction from fo_doc_gen introduced: packaged default rules,
the public names, `custom_recognizers` from YAML, and the promise that the
shipped defaults carry no organisation-specific terms.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
import yaml

import doc_sanitiser
from doc_sanitiser.engine import _build_custom_recognizers, load_rules

FIXTURE_RULES = Path(__file__).resolve().parent / "fixtures" / "test_rules.yaml"


def test_default_rules_are_packaged_and_load():
    assert doc_sanitiser.DEFAULT_RULES.is_file(), doc_sanitiser.DEFAULT_RULES
    rules = load_rules(doc_sanitiser.DEFAULT_RULES)
    assert rules["regex_patterns"], "default rules lost their regex pass"


def test_default_rules_are_company_neutral():
    """A template repo must not ship anyone's blocklist or recognizers. Real
    rules belong in the user's own file, passed with --rules."""
    rules = yaml.safe_load(doc_sanitiser.DEFAULT_RULES.read_text(encoding="utf-8"))
    assert rules.get("blocklist") in (None, []), rules.get("blocklist")
    assert rules.get("custom_recognizers") in (None, []), rules.get("custom_recognizers")


def test_iban_rule_precedes_phone_in_defaults():
    """Rule order is behaviour: PHONE above IBAN redacted IBANs as phone numbers."""
    types = [r["type"] for r in load_rules(doc_sanitiser.DEFAULT_RULES)["regex_patterns"]]
    assert types.index("IBAN") < types.index("PHONE"), types


def test_rules_only_with_defaults_needs_no_model():
    san = doc_sanitiser.build_sanitiser(use_ner=False)
    out, _ = doc_sanitiser.sanitise_text("Mail jan@example.org, rekening NL91ABNA0417164300.", san)
    assert out == "Mail [REDACTED:EMAIL], rekening [REDACTED:IBAN].", out


def test_public_names_and_deprecated_aliases():
    from doc_sanitiser import engine

    assert engine._SPACY_MODEL == engine.SPACY_MODEL == "nl_core_news_lg"
    assert engine._iter_paragraphs is engine.iter_docx_paragraphs
    assert engine._iter_pptx_paragraphs is engine.iter_pptx_paragraphs


def test_custom_recognizer_from_yaml_registered():
    pytest.importorskip("presidio_analyzer")
    recs = _build_custom_recognizers(load_rules(FIXTURE_RULES))
    assert "REF" in {r.supported_entities[0] for r in recs}


@pytest.mark.parametrize("missing", ["name", "type", "regex"])
def test_malformed_custom_recognizer_is_an_error(missing):
    """Skipping a broken entry would silently stop redacting what it describes."""
    pytest.importorskip("presidio_analyzer")
    entry = {"name": "n", "type": "REF", "regex": r"\bX-\d+\b"}
    del entry[missing]
    with pytest.raises(ValueError, match=missing):
        _build_custom_recognizers({"custom_recognizers": [entry]})


def test_module_entry_point_runs():
    res = subprocess.run(
        [sys.executable, "-m", "doc_sanitiser", "--help"],
        check=False, capture_output=True, text=True,
    )
    assert res.returncode == 0, res.stderr
    assert ".pptx" in res.stdout
