"""test_sanitiser_presidio.py — focused unit tests for the Presidio engine.

Covers:
  - BSN elfproef validation (valid passes through redactor, invalid is dropped)
  - ACME_KLANTNUMMER custom recognizer (VT-NNNNNN → REDACTED:REF)
  - marker overlap guard (existing [REDACTED:…] not re-redacted)
  - blocklist migration to DenyListRecognizer (still catches "Acme" etc.)
  - EU/Dutch surname expansion ("Ginkel van, Nick", "Leyen, von der, Ursula")
  - ORGANIZATION mapping + SAP-SUBSYSTEM labelling
  - the allow-list: FO vocabulary, ALM tooling and its issue keys survive

Each test calls sanitise_text() directly so we avoid the full DOCX round-trip
and only validate the engine's behaviour.
"""

from __future__ import annotations

from pathlib import Path

import pytest

_RULES = Path(__file__).resolve().parent / "fixtures" / "test_rules.yaml"
from doc_sanitiser.engine import (
    apply_presidio_to_text,
    build_sanitiser,
    compile_rules,
    sanitise_text,
)


@pytest.fixture(scope="module")
def sanitiser():
    """Build the sanitiser once per module — Presidio init is ~3s."""
    return build_sanitiser(_RULES, use_ner=True)


def _valid_bsn() -> str:
    """A BSN that satisfies the elfproef.

    Elfproef: sum((9-i)*digit[i] for i in 0..7) - digit[8] ≡ 0 (mod 11).
    Use 111222333: 9·1 + 8·1 + 7·1 + 6·2 + 5·2 + 4·2 + 3·3 + 2·3 = 69;
                   69 - 3 = 66; 66 % 11 == 0 → valid.
    """
    return "111222333"


def _invalid_bsn() -> str:
    """A 9-digit string that LOOKS like a BSN but fails elfproef."""
    # 123456789: sum = 9*1+8*2+7*3+6*4+5*5+4*6+3*7+2*8 = 240; 240 - 9 = 231;
    # 231 % 11 = 0 → actually valid! Try 123456788: 240 - 8 = 232; 232 % 11 = 1 → invalid.
    return "123456788"


def test_bsn_elfproef_accepts_valid(sanitiser):
    text = f"Mijn BSN is {_valid_bsn()}."
    out, log = sanitise_text(text, sanitiser, where="t")
    assert "[REDACTED:BSN]" in out, out
    assert any(e["type"] == "BSN" for e in log), log


def test_bsn_elfproef_rejects_invalid(sanitiser):
    text = f"Niet-bestaand 9-cijferig nummer {_invalid_bsn()}."
    _out, log = sanitise_text(text, sanitiser, where="t")
    # Invalid BSN must NOT become [REDACTED:BSN]. The digits may still be
    # redacted by another recognizer, but the BSN-typed redaction must not fire.
    bsn_hits = [e for e in log if e["type"] == "BSN"]
    assert not bsn_hits, f"invalid BSN was redacted as BSN: {bsn_hits}"


def test_acme_klantnummer_redacted(sanitiser):
    text = "Klantnummer VT-123456 is geldig."
    out, log = sanitise_text(text, sanitiser, where="t")
    assert "[REDACTED:REF]" in out, out
    assert any(
        e["type"] == "REF" and e["value"] == "VT-123456" for e in log
    ), log


def test_marker_overlap_guard(sanitiser):
    # Input ALREADY contains a marker. The Presidio pass must leave it alone
    # even though "Jan" / "NAME" might otherwise tempt spaCy.
    text = "Voor [REDACTED:NAME] gelden andere regels."
    out, _log = sanitise_text(text, sanitiser, where="t")
    assert out.count("[REDACTED:NAME]") == 1, out
    # No double-redaction of the marker itself
    assert "[REDACTED:NAME]" in out, out


def test_blocklist_via_blocklist_recognizer(sanitiser):
    # "Acme" is in sanitiser_rules.yaml blocklist. It is no longer caught by
    # the regex-pass blocklist loop (now empty) — it must come through the
    # Presidio blocklist recognizer.
    #
    # The redaction TYPE is deliberately not asserted: labels are operator
    # policy (ORG, ORG-INT-V, …) and are meant to be re-typed in the YAML
    # without breaking the engine's tests.
    text = "De medewerker werkt bij Acme."
    out, log = sanitise_text(text, sanitiser, where="t")
    assert "Acme" not in out, out
    assert any(
        e["pass"] == "presidio" and e["value"] == "Acme" for e in log
    ), log


def test_no_datetime_redaction(sanitiser):
    # Presidio's DATE_TIME builtin would happily flag any digit run. We must
    # NOT redact it — only entities mapped in _PRESIDIO_LABELS or in our
    # custom-recognizer passthrough set should survive.
    text = "Het was 2026-05-28 toen de melding kwam."
    out, log = sanitise_text(text, sanitiser, where="t")
    assert "[REDACTED:DATE_TIME]" not in out, out
    assert not any(e.get("type") == "DATE_TIME" for e in log), log


# ── EU / Dutch surname forms ──────────────────────────────────────────────────
# spaCy only tags the trailing given name, so without the expansion pass the
# surname survives — the biggest leak class in a Dutch FO.


@pytest.mark.parametrize(
    "text, surname",
    [
        ("Laatst gewijzigd door: Ginkel van, Nick", "Ginkel"),   # particle before comma
        ("Bekeken door Fentsahm, Thijs op maandag.", "Fentsahm"),  # plain surname first
        ("Leyen, von der, Ursula heeft getekend.", "Leyen"),     # particle in own group
        ("Afgestemd met Kraats van der, Patrick.", "Kraats"),    # multi-word particle
    ],
)
def test_surname_first_forms_redacted_whole(sanitiser, text, surname):
    out, _ = sanitise_text(text, sanitiser, where="t")
    assert surname not in out, f"surname leaked: {out}"
    assert "[REDACTED:NAME]" in out, out


def test_trailing_punctuation_is_not_swallowed(sanitiser):
    # spaCy runs the span onto following punctuation ("Ginkel van, Nick —"),
    # which would silently delete that punctuation from the document.
    text = "Bron: ABC-950 | door: Ginkel van, Nick — vastgelegd in Testrail."
    out, log = sanitise_text(text, sanitiser, where="t")
    assert "— vastgelegd" in out, out
    assert any(e["value"] == "Ginkel van, Nick" for e in log), log


def test_surname_expansion_does_not_eat_comma_lists(sanitiser):
    # "Proces" and "Analyse" are allow-listed precisely so that a comma list
    # whose second item spaCy mistakes for a person is not swallowed whole.
    text = "Voorbereiding: Proces, Werkinstructie, FD, TD."
    out, _ = sanitise_text(text, sanitiser, where="t")
    assert "Proces" in out, out


# ── ORGANIZATION mapping + SAP labelling ──────────────────────────────────────


def test_sap_module_redacted_as_subsystem(sanitiser):
    text = "Dit volgt het algemene proces dat in C4C Site wordt behandeld."
    out, log = sanitise_text(text, sanitiser, where="t")
    assert "C4C" not in out, out
    assert "[REDACTED:SAP-SUBSYSTEM]" in out, out
    assert any(e["type"] == "SAP-SUBSYSTEM" for e in log), log


def test_sap_vendor_name_kept(sanitiser):
    # The SAP-SUBSYSTEM label only reads sensibly if the vendor stays visible.
    text = "De koppeling loopt via CPI naar SAP."
    out, _ = sanitise_text(text, sanitiser, where="t")
    assert out.endswith("naar SAP."), out
    assert "[REDACTED:SAP-SUBSYSTEM]" in out, out


def test_organization_entity_is_mapped(sanitiser):
    # Regression: ORGANIZATION was absent from _PRESIDIO_LABELS, so every
    # organisation spaCy found was silently dropped.
    from doc_sanitiser.engine import _PRESIDIO_LABELS

    assert _PRESIDIO_LABELS["ORGANIZATION"] == "ORG"


# ── Allow-list: ALM tooling and FO vocabulary ─────────────────────────────────


def test_alm_tooling_and_issue_keys_survive(sanitiser):
    # ALM references carry the FO's traceability and are not business systems.
    text = "Bron: ABC-950 | Status: Open | Testscripts vastgelegd in Testrail, Jira gekoppeld."
    out, _ = sanitise_text(text, sanitiser, where="t")
    for keep in ("ABC-950", "Testrail", "Jira", "Testscripts"):
        assert keep in out, f"{keep!r} was redacted: {out}"


def test_issue_key_survives_when_spacy_runs_onto_punctuation(sanitiser):
    """The span must be normalised BEFORE the allow-pattern is tested.

    In a real provenance line spaCy tags 'ABC-320 |' — key plus trailing space
    and pipe — as ORGANIZATION. When the allow-pattern was checked against that
    untrimmed value it could not fullmatch, so the key was redacted and the
    chapter lost its traceability."""
    out, _ = sanitise_text(
        "Bron: ABC-320 | Status: Closed | Laatst gewijzigd: 2026-04-22",
        sanitiser, where="t",
    )
    assert "ABC-320" in out, out


def test_issue_key_with_digit_prefix_survives(sanitiser):
    # P42-1575 does not match [A-Z]{2,4}-\d+ — the allow pattern must allow a
    # digit inside the project prefix.
    out, _ = sanitise_text("Zie P42-1575 voor details.", sanitiser, where="t")
    assert "P42-1575" in out, out


def test_allow_pattern_does_not_override_explicit_recognizer(sanitiser):
    # VT-123456 matches the ALM issue-key allow pattern by shape, but it is a
    # Acme klantnummer caught by our own recognizer — explicit rules win.
    out, log = sanitise_text("Klant VT-123456 en issue ABC-950.", sanitiser, where="t")
    assert "[REDACTED:REF]" in out, out
    assert "VT-123456" not in out, out
    assert "ABC-950" in out, out
    assert any(e["type"] == "REF" for e in log), log


# ── Blocklist boundaries + filenames ──────────────────────────────────────────
# Company names hide inside document names. Presidio's own deny_list uses \W
# boundaries and `_` is a word character, so "Acme_Globex" never matched
# while the hyphenated "IT-GLOBEX-EIB" did — the same name redacted in one
# place and not the other.


def test_blocklist_matches_across_underscores(sanitiser):
    # Both names are glued by an underscore, which Presidio's own deny_list
    # (\W boundaries) treats as a word character and therefore never matches.
    out, _ = sanitise_text("Zie 30-11-2024_EIB proces Acme_Globex.", sanitiser, where="t")
    assert "Acme" not in out, out
    assert "Globex" not in out, out


def test_blocklist_does_not_match_inside_a_longer_word(sanitiser):
    """Boundary is "not a letter or digit", so the blocklisted "EIB" must not
    fire inside Eibergen/EIBERS. Asserted on the log rather than the text:
    spaCy independently tags both as LOCATION/ORGANIZATION, which is a separate
    (and defensible) decision — what must not happen is a SYSTEM redaction."""
    _, log = sanitise_text("Het dorp Eibergen en EIBERS blijven staan.", sanitiser, where="t")
    assert not [e for e in log if e["type"] == "SYSTEM"], log


def test_filename_embedding_a_blocklisted_term_is_redacted(sanitiser):
    out, log = sanitise_text("Bijlage: 20250506-IT-GLOBEX-EIB.pptx", sanitiser, where="t")
    assert "[REDACTED:FILE]" in out, out
    assert any(
        e["type"] == "FILE" and e["value"] == "20250506-IT-GLOBEX-EIB.pptx" for e in log
    ), log


def test_ordinary_filename_is_left_alone(sanitiser):
    out, _ = sanitise_text("Zie handleiding.pdf en overzicht_2026.xlsx.", sanitiser, where="t")
    assert "handleiding.pdf" in out and "overzicht_2026.xlsx" in out, out


def test_headings_still_get_the_blocklist(sanitiser):
    """Regression: _is_heading used to skip the Presidio pass entirely. Once the
    blocklist moved into Presidio that silently exempted every heading from it."""
    log: list = []
    out = apply_presidio_to_text(
        "S5 – Initech afgerond, doorzetten naar Umbrella",
        sanitiser, "h", log, deterministic_only=True,
    )
    assert "Initech" not in out and "Umbrella" not in out, out


def test_deterministic_only_suppresses_statistical_ner(sanitiser):
    """The other half of the heading contract: spaCy's guesses stay out, which
    is why the guard existed in the first place."""
    log: list = []
    out = apply_presidio_to_text(
        "Hoofdstuk 3 – Jan Bakker in Utrecht",
        sanitiser, "h", log, deterministic_only=True,
    )
    assert "Jan Bakker" in out and "Utrecht" in out, out


def test_sanitise_text_forwards_deterministic_only(sanitiser):
    """The string API is what the FO pipeline calls (fo_from_analyzer._sanitise_pieces),
    and it had no way to ask for heading mode — so pipeline headings got full NER while
    DOCX headings did not. Differential test: same text, both modes."""
    text = "Initech en Jan Bakker"

    full, _ = sanitise_text(text, sanitiser, where="t")
    heading, _ = sanitise_text(text, sanitiser, where="t", deterministic_only=True)

    assert "Initech" not in heading, heading   # blocklist fires in both modes
    assert "Jan Bakker" in heading, heading       # statistical NER does not
    assert "Jan Bakker" not in full, full         # ... but does on the normal path


# ── Regex-pass guards ─────────────────────────────────────────────────────────


def test_document_filename_not_treated_as_url(sanitiser):
    # ".do" is a real TLD, so Presidio's URL recognizer matched "versie.do"
    # inside "versie.docx".
    out, log = sanitise_text("Zie bijlage versie.docx voor de tekst.", sanitiser, where="t")
    assert "versie.docx" in out, out
    assert not any(e.get("type") == "URL" for e in log), log


def test_postcode_rule_is_case_sensitive(sanitiser):
    # Case-insensitively, [A-Z]{2} matched ordinary words: "3863 en".
    out, log = sanitise_text("Tussen 3863 en 3542 AD ligt het gebied.", sanitiser, where="t")
    assert "3863 en" in out, out
    assert any(
        e.get("type") == "POSTAL_CODE" and e.get("value") == "3542 AD" for e in log
    ), log


def test_phone_log_records_full_match(sanitiser):
    # findall() returned the "(\+31|0031|0)" capture group, so the audit trail
    # recorded PHONE: "0" instead of the number.
    _, log = sanitise_text("Bel 06-12345678 voor vragen.", sanitiser, where="t")
    phone = [e for e in log if e["type"] == "PHONE"]
    assert phone and phone[0]["value"] == "06-12345678", log


def test_zero_width_chars_stripped(sanitiser):
    out, _ = sanitise_text("Testen\u200b|\u200bVastleggen", sanitiser, where="t")
    assert "\u200b" not in out, repr(out)


def test_compile_rules_honours_per_rule_ignorecase():
    rules = {
        "regex_patterns": [
            {"type": "A", "pattern": r"\bab\b"},                       # default: True
            {"type": "B", "pattern": r"\bcd\b", "ignorecase": False},
        ]
    }
    compiled, _ = compile_rules(rules)
    assert compiled[0][1].search("AB is hier")
    assert not compiled[1][1].search("CD is hier")
    assert compiled[1][1].search("cd is hier")
