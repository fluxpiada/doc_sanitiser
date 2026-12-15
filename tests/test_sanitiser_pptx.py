"""
test_sanitiser_pptx.py — PPTX support in doc_sanitiser.

Builds a small deck with text in every place the traversal must reach (title,
body, table cell, grouped shape, speaker notes, slide layout, core properties)
and checks each one comes out redacted, the deck stays structurally intact, and
slide titles keep the heading contract (blocklist yes, statistical NER no).

    pytest tests/test_sanitiser_pptx.py -v
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import PP_PLACEHOLDER
from pptx.util import Inches

_RULES = Path(__file__).resolve().parent / "fixtures" / "test_rules.yaml"
from doc_sanitiser.engine import (
    _iter_pptx_paragraphs,
    build_sanitiser,
    main,
    process_pptx,
)

EMAIL = "j.bakker@acme.nl"
PHONE = "06-12345678"


def _build_deck(path: Path) -> None:
    prs = Presentation()
    prs.core_properties.author = "Bakker, Jan"
    prs.core_properties.last_modified_by = "Maria de Vries"

    # Slide 1 — title + body placeholder
    s1 = prs.slides.add_slide(prs.slide_layouts[1])  # Title and Content
    s1.shapes.title.text = "S5 – Initech afgerond, Jan Bakker in Utrecht"
    s1.placeholders[1].text_frame.text = f"Body mail {EMAIL}"

    # Slide 2 — table, group, notes
    s2 = prs.slides.add_slide(prs.slide_layouts[6])  # Blank
    table = s2.shapes.add_table(2, 2, Inches(1), Inches(1), Inches(4), Inches(1)).table
    table.cell(0, 0).text = "Contact"
    table.cell(1, 1).text = f"Tabel mail {EMAIL}"
    group = s2.shapes.add_group_shape()
    box = group.shapes.add_textbox(Inches(1), Inches(3), Inches(4), Inches(1))
    box.text_frame.text = f"Groep tel {PHONE}"
    s2.notes_slide.notes_text_frame.text = (
        f"Notitie: bel Jan Bakker op {PHONE}, BSN 111222333."
    )

    # Layout — footer text that lives outside any slide (LayoutShapes is
    # read-only in python-pptx, so fill the layout's own footer placeholder).
    footer = next(
        sh for sh in prs.slide_layouts[6].placeholders
        if sh.placeholder_format.type == PP_PLACEHOLDER.FOOTER
    )
    footer.text_frame.text = f"Layout mail {EMAIL}"

    prs.save(str(path))


def _all_text(prs) -> dict[str, str]:
    out: dict[str, str] = {}
    for p, where, _ in _iter_pptx_paragraphs(prs):
        out[where] = out.get(where, "") + "\n" + p.text
    return out


@pytest.fixture(scope="module")
def rules_sanitiser():
    """Rules-only (no spaCy): built once, it is stateless across calls."""
    return build_sanitiser(_RULES, use_ner=False)


@pytest.fixture
def deck(tmp_path) -> Path:
    path = tmp_path / "deck.pptx"
    _build_deck(path)
    return path


# ── Rules-only: traversal reaches every location ─────────────────────────────


def test_traversal_reaches_every_location(deck):
    wheres = set(_all_text(Presentation(str(deck))))
    for expected in ("slide1", "slide2:table", "slide2", "slide2:notes"):
        assert expected in wheres, wheres
    assert any(w.startswith("master1:layout") for w in wheres), wheres


def test_rules_pass_redacts_all_locations(deck, rules_sanitiser):
    prs = Presentation(str(deck))
    n_shapes = [len(s.shapes) for s in prs.slides]

    rule_log, _ = process_pptx(prs, rules_sanitiser)
    prs.save(str(deck))

    reopened = Presentation(str(deck))
    text = _all_text(reopened)
    blob = "\n".join(text.values())
    assert EMAIL not in blob and PHONE not in blob, blob
    for where in ("slide1", "slide2:table", "slide2", "slide2:notes"):
        assert "[REDACTED:" in text[where], (where, text[where])

    # Structure intact
    assert [len(s.shapes) for s in reopened.slides] == n_shapes

    # Core properties: person fields get blanket redaction
    assert reopened.core_properties.author == "[REDACTED:NAME]"
    assert reopened.core_properties.last_modified_by == "[REDACTED:NAME]"

    # Log locations are readable strings
    assert {e["paragraph"] for e in rule_log} >= {"slide1", "slide2:notes", "core:author"}


# ── CLI end-to-end ───────────────────────────────────────────────────────────


def test_cli_writes_sanitised_pptx_and_report(deck, tmp_path):
    out_dir = tmp_path / "out"
    res = subprocess.run(
        [sys.executable, "-m", "doc_sanitiser", str(deck), "--rules", str(_RULES),
         "--output-dir", str(out_dir),
         "--no-presidio", "--report"],
        check=False, capture_output=True, text=True,
    )
    assert res.returncode == 0, res.stdout + res.stderr

    out = out_dir / "deck_sanitised.pptx"
    assert out.exists()
    blob = "\n".join(_all_text(Presentation(str(out))).values())
    assert EMAIL not in blob

    report = json.loads((out_dir / "deck_cleaner_report.json").read_text())
    assert report["output"].endswith("deck_sanitised.pptx")
    assert report["summary"]["total"] > 0


def test_cli_rejects_unsupported_suffix(tmp_path, monkeypatch, capsys):
    bad = tmp_path / "notes.txt"
    bad.write_text("hallo")
    monkeypatch.setattr(sys, "argv", ["sanitiser.py", str(bad), "--no-presidio"])
    assert main() == 1
    assert ".pptx" in capsys.readouterr().out


# ── Presidio: heading contract on slide titles + NER in notes ────────────────


@pytest.fixture(scope="module")
def presidio_sanitiser():
    pytest.importorskip("presidio_analyzer")
    pytest.importorskip("nl_core_news_lg")
    return build_sanitiser(_RULES, use_ner=True)


def test_slide_title_is_deterministic_only(deck, presidio_sanitiser):
    prs = Presentation(str(deck))
    process_pptx(prs, presidio_sanitiser)
    title = prs.slides[0].shapes.title.text_frame.text
    assert "Initech" not in title, title        # blocklist fires on titles
    assert "Jan Bakker" in title, title            # statistical NER does not


def test_notes_get_full_presidio_pass(deck, presidio_sanitiser):
    prs = Presentation(str(deck))
    process_pptx(prs, presidio_sanitiser)
    notes = prs.slides[1].notes_slide.notes_text_frame.text
    assert "Jan Bakker" not in notes, notes
    assert "111222333" not in notes, notes


# ── Write-back fidelity ──────────────────────────────────────────────────────


def _one_paragraph_deck():
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1))
    para = box.text_frame.paragraphs[0]
    run = para.add_run()
    run.text = "FEATURE:"
    run.font.bold = True
    run.font.color.rgb = RGBColor(0x12, 0x34, 0x56)
    para.add_line_break()
    tail = para.add_run()
    tail.text = f"mail {EMAIL}"
    return prs, para


def test_line_break_survives_redaction(rules_sanitiser):
    """Regression: run.text = '…\\v…' escaped a <a:br/> to a literal '_x000B_'
    and left the original break in place (seen on a real one-pager deck)."""
    prs, para = _one_paragraph_deck()
    process_pptx(prs, rules_sanitiser)

    assert "_x000B_" not in para.text, repr(para.text)
    assert para.text.count("\v") == 1, repr(para.text)
    assert para.text.startswith("FEATURE:\v"), repr(para.text)
    assert EMAIL not in para.text
    # First run's formatting carried onto the rebuilt runs
    assert all(r.font.bold for r in para.runs)
    assert para.runs[-1].font.color.rgb == (0x12, 0x34, 0x56)


def test_zero_width_only_change_leaves_runs_alone(rules_sanitiser):
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    para = slide.shapes.add_textbox(
        Inches(1), Inches(1), Inches(4), Inches(1)
    ).text_frame.paragraphs[0]
    para.add_run().text = "BESCHRIJVING"
    para.add_run().text = "\u200b"

    process_pptx(prs, rules_sanitiser)
    assert len(para.runs) == 2
