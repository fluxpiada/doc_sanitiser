"""Blacklist file (.md/.txt): parsing, loading, saving, and merging into a Sanitiser.

Rules-only — no language model needed."""

from __future__ import annotations

from pathlib import Path

import pytest

from doc_sanitiser.blocklist_file import (
    BlocklistFileError,
    format_blocklist,
    load_blocklist_file,
    load_blocklist_files,
    parse_blocklist_text,
    save_blocklist_file,
)
from doc_sanitiser.engine import apply_rules_to_text, build_sanitiser

_RULES = Path(__file__).resolve().parent / "fixtures" / "test_rules.yaml"


# ── parsing ──────────────────────────────────────────────────────────────────


def test_parse_accepts_bullets_comments_labels_and_quotes():
    text = """\
# Klant Zeemeeuw
<!-- a markdown comment -->

- Zeemeeuw
* Ridderkerk | loc
+ "Jan de Vries" | NAME
1. Project Albatros | PROJECT-X
2) 'Acme Water'
Plain term
"""
    assert parse_blocklist_text(text) == [
        {"term": "Zeemeeuw", "type": "CUSTOM"},
        {"term": "Ridderkerk", "type": "LOC"},
        {"term": "Jan de Vries", "type": "NAME"},
        {"term": "Project Albatros", "type": "PROJECT-X"},
        {"term": "Acme Water", "type": "CUSTOM"},
        {"term": "Plain term", "type": "CUSTOM"},
    ]


def test_parse_deduplicates_first_wins():
    assert parse_blocklist_text("- Zeemeeuw | ORG\n- Zeemeeuw\n") == [
        {"term": "Zeemeeuw", "type": "ORG"}
    ]


def test_parse_splits_on_the_last_pipe():
    assert parse_blocklist_text("A|B Holding | ORG") == [
        {"term": "A|B Holding", "type": "ORG"}
    ]


@pytest.mark.parametrize(
    ("line", "fragment"),
    [
        ("- Zeemeeuw | 9LIVES", "label"),
        ("- Zeemeeuw | two words", "label"),
        ("- | ORG", "no term"),
        ("- AB", "too short"),
    ],
)
def test_parse_rejects_unusable_line_with_its_line_number(line, fragment):
    with pytest.raises(BlocklistFileError, match=fragment) as exc:
        parse_blocklist_text(f"# header\n{line}\n", source="list.md")
    assert "list.md:2" in str(exc.value)


# ── loading ──────────────────────────────────────────────────────────────────


def test_load_reads_md_and_txt_and_strips_bom(tmp_path):
    md = tmp_path / "a.md"
    md.write_bytes("﻿- Zeemeeuw\n".encode())
    txt = tmp_path / "b.TXT"
    txt.write_text("Ridderkerk\n", encoding="utf-8")
    assert load_blocklist_file(md) == [{"term": "Zeemeeuw", "type": "CUSTOM"}]
    assert load_blocklist_file(txt) == [{"term": "Ridderkerk", "type": "CUSTOM"}]


def test_load_rejects_other_suffix_and_missing_file(tmp_path):
    bad = tmp_path / "list.yaml"
    bad.write_text("- Zeemeeuw\n")
    with pytest.raises(BlocklistFileError, match=r"\.md or \.txt"):
        load_blocklist_file(bad)
    with pytest.raises(BlocklistFileError, match="not found"):
        load_blocklist_file(tmp_path / "missing.md")


def test_load_files_merges_and_dedups(tmp_path):
    a = tmp_path / "a.md"
    a.write_text("- Zeemeeuw\n- Ridderkerk | LOC\n")
    b = tmp_path / "b.txt"
    b.write_text("Ridderkerk\nAlbatros\n")
    assert [e["term"] for e in load_blocklist_files([a, b])] == [
        "Zeemeeuw", "Ridderkerk", "Albatros",
    ]
    assert load_blocklist_files([a, b])[1]["type"] == "LOC"


# ── saving ───────────────────────────────────────────────────────────────────


def test_save_round_trips(tmp_path):
    entries = [{"term": "Zeemeeuw", "type": "CUSTOM"}, {"term": "Ridderkerk", "type": "LOC"}]
    path = tmp_path / "sub" / "picks.md"
    assert save_blocklist_file(path, entries, header="Picked terms") == 2
    assert path.read_text().startswith("# Picked terms\n")
    assert load_blocklist_file(path) == entries


def test_save_merges_into_existing_file(tmp_path):
    path = tmp_path / "picks.txt"
    path.write_text("# mine\n- Zeemeeuw | ORG")  # no trailing newline
    added = save_blocklist_file(
        path, [{"term": "Zeemeeuw", "type": "CUSTOM"}, {"term": "Albatros", "type": "CUSTOM"}]
    )
    assert added == 1
    assert load_blocklist_file(path) == [
        {"term": "Zeemeeuw", "type": "ORG"},  # the user's own label is kept
        {"term": "Albatros", "type": "CUSTOM"},
    ]
    assert path.read_text().startswith("# mine\n")


def test_save_refuses_unreadable_suffix(tmp_path):
    with pytest.raises(BlocklistFileError):
        save_blocklist_file(tmp_path / "picks.yaml", [{"term": "Zeemeeuw", "type": "CUSTOM"}])


def test_format_omits_default_label():
    assert format_blocklist([{"term": "A1b", "type": "CUSTOM"}, {"term": "C2d", "type": "ORG"}]) == (
        "- A1b\n- C2d | ORG\n"
    )


# ── merging into a Sanitiser ─────────────────────────────────────────────────


def test_extra_blocklist_merges_into_rules_only_sanitiser():
    extra = [{"term": "Zeemeeuw", "type": "CUSTOM"}, {"term": "Acme", "type": "CUSTOM"}]
    s = build_sanitiser(_RULES, use_ner=False, extra_blocklist=extra)
    terms = [e["term"] for e in s.blocklist]
    assert "Zeemeeuw" in terms
    assert terms.count("Acme") == 1          # already in the YAML: not duplicated
    assert "zeemeeuw" in s.blocklist_terms


def test_extra_blocklist_term_redacts_whole_filename_without_presidio():
    s = build_sanitiser(
        _RULES, use_ner=False, extra_blocklist=[{"term": "Zeemeeuw", "type": "CUSTOM"}]
    )
    log: list = []
    out = apply_rules_to_text("Zie 2025_Zeemeeuw_plan.docx en handleiding.pdf", s, 0, log)
    assert out == "Zie [REDACTED:FILE] en handleiding.pdf"


def test_extra_blocklist_beats_the_allow_list():
    s = build_sanitiser(
        _RULES, use_ner=False, extra_blocklist=[{"term": "Werkinstructie", "type": "CUSTOM"}]
    )
    assert "Werkinstructie" not in s.allow_list
    assert "Proces" in s.allow_list
