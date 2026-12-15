"""Proper-noun review: selection parsing and prompts (no model), candidate
detection, extend_blocklist and the CLI review flow (Presidio + spaCy)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from docx import Document

from doc_sanitiser.blocklist_file import load_blocklist_file
from doc_sanitiser.engine import (
    REVIEW_RECOGNIZER,
    build_sanitiser,
    extend_blocklist,
    main,
    sanitise_text,
)
from doc_sanitiser.proper_nouns import (
    Candidate,
    ReviewUnavailable,
    find_candidates,
    parse_selection,
    prompt_save,
    prompt_selection,
)

_RULES = Path(__file__).resolve().parent / "fixtures" / "test_rules.yaml"


def _script(*answers):
    """An `ask` that replays answers, then behaves like end of input."""
    it = iter(answers)

    def ask(_prompt):
        try:
            return next(it)
        except StopIteration:
            raise EOFError from None

    return ask


# ── selection parsing + prompts (no model) ───────────────────────────────────


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("all", [0, 1, 2, 3, 4]),
        ("Alle", [0, 1, 2, 3, 4]),
        ("", []),
        ("none", []),
        ("geen", []),
        ("1,3", [0, 2]),
        ("2-4", [1, 2, 3]),
        ("4-2", [1, 2, 3]),
        (" 1, 3 5 ", [0, 2, 4]),
        ("1,1,1-2", [0, 1]),
    ],
)
def test_parse_selection(answer, expected):
    assert parse_selection(answer, 5) == expected


@pytest.mark.parametrize("answer", ["0", "6", "1-9", "x", "1;2", "-3"])
def test_parse_selection_rejects(answer):
    with pytest.raises(ValueError):
        parse_selection(answer, 5)


_CANDS = [Candidate("Zeemeeuw", 3, "…de Zeemeeuw…"), Candidate("Ridderkerk", 1, "…")]


def test_prompt_selection_reasks_on_bad_input():
    shown: list[str] = []
    picked = prompt_selection(_CANDS, ask=_script("9", "2"), out=shown.append)
    assert picked == [_CANDS[1]]
    assert any("outside" in line for line in shown)
    assert any("Zeemeeuw  (3×)" in line for line in shown)


def test_prompt_selection_end_of_input_means_none():
    assert prompt_selection(_CANDS, ask=_script(), out=lambda _s: None) == []


def test_prompt_selection_without_candidates_does_not_ask():
    def ask(_prompt):
        raise AssertionError("must not ask")

    assert prompt_selection([], ask=ask, out=lambda _s: None) == []


def test_prompt_save_declined(tmp_path):
    assert prompt_save(["Zeemeeuw"], tmp_path / "x.md", ask=_script("n"), out=print) is None
    assert not (tmp_path / "x.md").exists()


def test_prompt_save_default_path_and_reask_on_bad_path(tmp_path):
    default = tmp_path / "x_blacklist.md"
    got = prompt_save(
        ["Zeemeeuw", "Ridderkerk"], default,
        ask=_script("y", str(tmp_path / "wrong.yaml"), ""), out=lambda _s: None,
    )
    assert got == default
    assert [e["term"] for e in load_blocklist_file(default)] == ["Zeemeeuw", "Ridderkerk"]


def test_review_unavailable_without_model():
    s = build_sanitiser(_RULES, use_ner=False)
    with pytest.raises(ReviewUnavailable):
        find_candidates(["Overleg met Zeemeeuw."], s)
    with pytest.raises(ValueError):
        extend_blocklist(s, [{"term": "Zeemeeuw", "type": "CUSTOM"}])


# ── with the model ───────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def presidio_sanitiser():
    pytest.importorskip("presidio_analyzer")
    pytest.importorskip("nl_core_news_lg")
    return build_sanitiser(_RULES, use_ner=True)


@pytest.mark.presidio
def test_candidates_skip_markers_allow_list_blocklist_and_digits(presidio_sanitiser):
    texts = [
        "Overleg met [REDACTED:NAME] over Jira en ABC-950 bij Acme.",
        "Neem contact op met De Vries over de Belastingdienst en Rijkswaterstaat.",
        "Het systeem X200 draait bij Rijkswaterstaat.",
    ]
    terms = {c.term: c for c in find_candidates(texts, presidio_sanitiser)}
    assert "De Vries" in terms                       # particle grouped into one name
    assert terms["Rijkswaterstaat"].count == 2
    assert "Belastingdienst" in terms                # capitalised mid-sentence, not PROPN
    for absent in ("REDACTED", "NAME", "Jira", "ABC-950", "Acme", "X200", "Neem", "Het"):
        assert absent not in terms, absent
    assert next(iter(terms)) == "Rijkswaterstaat"    # most frequent first


@pytest.mark.presidio
def test_candidates_do_not_glue_across_in(presidio_sanitiser):
    terms = [c.term for c in find_candidates(
        ["Gisteren sprak Zeemeeuw in Ridderkerk met Albatros."], presidio_sanitiser
    )]
    assert not any(" in " in t for t in terms), terms


@pytest.mark.presidio
def test_example_never_cuts_a_marker(presidio_sanitiser):
    text = "Overleg tussen [REDACTED:NAME] en [REDACTED:ORG] en Rijkswaterstaat vandaag."
    (cand,) = [c for c in find_candidates([text], presidio_sanitiser) if c.term == "Rijkswaterstaat"]
    assert "[REDACTED:ORG]" in cand.example


@pytest.mark.presidio
def test_extend_blocklist_redacts_without_reloading_spacy(presidio_sanitiser, monkeypatch):
    import spacy

    def no_load(*_a, **_k):
        raise AssertionError("spaCy must not be reloaded")

    monkeypatch.setattr(spacy, "load", no_load)
    text = "Rijkswaterstaat en Werkinstructie van Zeemeeuw."
    extended = extend_blocklist(
        presidio_sanitiser,
        [{"term": "Rijkswaterstaat", "type": "CUSTOM"},
         {"term": "Werkinstructie", "type": "PROC"}],
    )
    out, log = sanitise_text(text, extended)
    assert "Rijkswaterstaat" not in out and "[REDACTED:CUSTOM]" in out
    assert "[REDACTED:PROC]" in out                      # beats the allow-list
    review = [e for e in log if e.get("recognizer") == REVIEW_RECOGNIZER]
    assert {e["value"] for e in review} == {"Rijkswaterstaat", "Werkinstructie"}

    # The original sanitiser is untouched.
    out_orig, _ = sanitise_text(text, presidio_sanitiser)
    assert "Werkinstructie" in out_orig
    assert "Werkinstructie" in presidio_sanitiser.allow_list


@pytest.mark.presidio
def test_extend_blocklist_ignores_known_terms(presidio_sanitiser):
    assert extend_blocklist(presidio_sanitiser, [{"term": "acme", "type": "X"}]) is presidio_sanitiser


@pytest.mark.presidio
def test_extra_blocklist_redacts_in_text(presidio_sanitiser):
    s = build_sanitiser(
        _RULES, extra_blocklist=[{"term": "Zeemeeuw", "type": "CUSTOM"},
                                 {"term": "Proces", "type": "STEP"}],
    )
    out, _ = sanitise_text("Proces Zeemeeuw_v2 loopt.", s)
    assert out == "[REDACTED:STEP] [REDACTED:CUSTOM]_v2 loopt."


# ── CLI ──────────────────────────────────────────────────────────────────────


def _docx(path: Path) -> Path:
    doc = Document()
    doc.add_heading("Plan Zeemeeuw", level=1)
    doc.add_paragraph("Gisteren spraken we met de Belastingdienst over Zeemeeuw.")
    doc.add_paragraph("Daarna volgde Rijkswaterstaat met een voorstel.")
    doc.save(path)
    return path


def _cli(args, stdin=""):
    return subprocess.run(
        [sys.executable, "-m", "doc_sanitiser", *map(str, args), "--rules", str(_RULES)],
        check=False, capture_output=True, text=True, input=stdin,
    )


def _body(path: Path) -> str:
    return "\n".join(p.text for p in Document(str(path)).paragraphs)


def test_cli_blocklist_with_no_presidio_warns(tmp_path):
    src = _docx(tmp_path / "doc.docx")
    bl = tmp_path / "bl.md"
    bl.write_text("- Zeemeeuw\n")
    res = _cli([src, "--output-dir", tmp_path / "out", "--no-presidio", "--blocklist", bl])
    assert res.returncode == 0, res.stdout + res.stderr
    assert "1 term(s) from bl.md" in res.stdout
    assert "only applied inside filenames" in res.stdout


def test_cli_bad_blocklist_exits_1(tmp_path):
    src = _docx(tmp_path / "doc.docx")
    bl = tmp_path / "bl.md"
    bl.write_text("- Zeemeeuw | 1BAD\n")
    res = _cli([src, "--output-dir", tmp_path / "out", "--no-presidio", "--blocklist", bl])
    assert res.returncode == 1
    assert "bl.md:1" in res.stdout


def test_cli_never_prompts_without_a_terminal(tmp_path, monkeypatch):
    src = _docx(tmp_path / "doc.docx")

    def no_input(*_a):
        raise AssertionError("must not prompt")

    monkeypatch.setattr("builtins.input", no_input)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False, raising=False)
    monkeypatch.setattr(
        sys, "argv",
        ["doc-sanitiser", str(src), "--rules", str(_RULES),
         "--output-dir", str(tmp_path / "out"), "--no-presidio"],
    )
    assert main() == 0


@pytest.mark.presidio
def test_cli_review_picks_redacts_and_saves(tmp_path, presidio_sanitiser):
    src = _docx(tmp_path / "doc.docx")
    out_dir = tmp_path / "out"
    # pick everything, save to the default path
    res = _cli([src, "--output-dir", out_dir, "--review-proper-nouns", "--report"],
               stdin="all\ny\n\n")
    assert res.returncode == 0, res.stdout + res.stderr
    assert "Review — your picks" in res.stdout

    body = _body(out_dir / "doc_sanitised.docx")
    assert "Rijkswaterstaat" not in body
    assert "Belastingdienst" not in body
    report = json.loads((out_dir / "doc_cleaner_report.json").read_text())
    assert any(e["pass"] == "review" for e in report["log"])

    saved = out_dir / "doc_blacklist.md"
    terms = {e["term"] for e in load_blocklist_file(saved)}
    assert {"Rijkswaterstaat", "Belastingdienst"} <= terms

    # Re-running with the saved file gives the same text, with no questions.
    res2 = _cli([src, "--output-dir", tmp_path / "out2", "--blocklist", saved, "--no-input"])
    assert res2.returncode == 0, res2.stdout + res2.stderr
    assert _body(tmp_path / "out2" / "doc_sanitised.docx") == body


@pytest.mark.presidio
def test_cli_review_with_no_input_only_lists(tmp_path, presidio_sanitiser):
    src = _docx(tmp_path / "doc.docx")
    res = _cli([src, "--output-dir", tmp_path / "out", "--review-proper-nouns", "--no-input"])
    assert res.returncode == 0, res.stdout + res.stderr
    assert "Rijkswaterstaat" in res.stdout                     # listed …
    assert "Rijkswaterstaat" in _body(tmp_path / "out" / "doc_sanitised.docx")  # … not redacted
    assert not (tmp_path / "out" / "doc_blacklist.md").exists()
