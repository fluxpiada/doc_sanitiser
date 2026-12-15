"""
doc_sanitiser.engine — offline DOCX/PPTX sanitiser for AVG/GDPR + Wbke compliance.

Two passes, fully offline:
  1. Rules     — regex patterns from the rules YAML (deterministic).
  2. Presidio  — Microsoft Presidio Analyzer driving spaCy nl_core_news_lg.
                 Built-in PERSON/LOCATION/ORGANIZATION/EMAIL/PHONE/IBAN/IP/NRP
                 recognizers plus custom recognizers: NL_BSN with elfproef
                 validation, any `custom_recognizers:` from the rules YAML
                 (e.g. a customer-number pattern), and one recognizer per
                 redaction type built from the YAML blocklist. Detected given
                 names are widened over their surname block so EU/Dutch
                 "Surname, Firstname" forms redact whole.

Precision comes from the rules' allow_list / allow_patterns: domain vocabulary
and ALM references (Jira/TestRail tool names and issue keys) are never
redacted — the latter would destroy a document's traceability.

Both passes write [REDACTED:<TYPE>] markers into the document in place,
preserving the original Word/PowerPoint styling. Output: <stem>_sanitised.docx
(or .pptx — the input's suffix is kept), with an optional
<stem>_cleaner_report.json audit log. PPTX coverage: slide text, grouped
shapes, table cells, speaker notes, slide masters/layouts, core properties.

Usage:
    doc-sanitiser <input.docx|input.pptx>
                  [--output-dir output/]
                  [--rules my_rules.yaml]   # default: the packaged generic rules
                  [--no-presidio]           # rules-only, skip Presidio
                  [--no-ner]                # deprecated alias for --no-presidio
                  [--report]                # write _cleaner_report.json
                  [--blocklist terms.md]    # extra terms, one per line (repeatable)
                  [--review-proper-nouns]   # pick leftover names to redact as well
                  [--no-input]              # never ask (scripts)

Run in a terminal without --blocklist / --review-proper-nouns, it asks for both.
"""

from __future__ import annotations

import argparse
import copy
import dataclasses
import json
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from importlib import resources
from pathlib import Path
from typing import Protocol

import yaml
from docx import Document
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE, PP_PLACEHOLDER
from pptx.oxml.ns import qn

from .blocklist_file import (
    DEFAULT_TYPE,
    BlocklistFileError,
    load_blocklist_file,
    load_blocklist_files,
)
from .proper_nouns import find_candidates, prompt_save, prompt_selection

# The packaged, company-neutral rules. Callers with their own rules (blocklist,
# allow-list, custom recognizers) pass `rules_path` explicitly.
DEFAULT_RULES = Path(
    str(resources.files("doc_sanitiser").joinpath("rules", "default_rules.yaml"))
)
_DEFAULT_RULES = DEFAULT_RULES


class ContentBlock(Protocol):
    """What `sanitise_blocks` needs: a dataclass with these three fields.
    Any such dataclass works — `dataclasses.replace` produces the copies."""

    text: str
    headers: list
    rows: list


_REDACTED_MARKER_RE = re.compile(r"\[REDACTED:[A-Z_-]+\]")
SPACY_MODEL = "nl_core_news_lg"
_SPACY_MODEL = SPACY_MODEL  # deprecated alias, kept for one version
_DEFAULT_SCORE_THRESHOLD = 0.4

# Presidio entity name → redaction taxonomy label. Built-in entities only.
# Custom recognizers (NL_BSN, custom_recognizers, blocklist types) set
# their supported_entity to the redaction type directly and are passed through
# verbatim — they do NOT need an entry here.
_PRESIDIO_LABELS = {
    "PERSON":        "NAME",
    "LOCATION":      "LOC",
    "NRP":           "ORG",
    # spaCy's ORG → Presidio ORGANIZATION. Without this entry every organisation
    # the model finds was silently dropped, which is how SAP module names
    # (C4C, C/4HANA) and uppercase user IDs survived into "sanitised" FOs.
    # Enumerated terms still win the label: a blocklist DenyList hit scores 1.0
    # against spaCy's 0.85, and overlap resolution keeps the higher score, so
    # C4C lands as SAP-SUBSYSTEM while an unlisted org falls back to ORG.
    "ORGANIZATION":  "ORG",
    "EMAIL_ADDRESS": "EMAIL",
    "PHONE_NUMBER":  "PHONE",
    "IBAN_CODE":     "IBAN",
    "IP_ADDRESS":    "IP",
    "URL":           "URL",
}
# Built-in entities Presidio surfaces that we intentionally do NOT redact
# (kept here as documentation; anything not in _PRESIDIO_LABELS and not
# emitted by a custom recognizer is dropped):
#   DATE_TIME, CREDIT_CARD, US_*, UK_*, etc.

# Zero-width characters: pandoc-rendered tables are littered with U+200B, which
# spaCy happily swallows into an entity span ("Testen​|​|​|"). Stripped from
# every string before either pass — they are invisible, so removing them does
# not change the rendered document, but it keeps spans (and the audit log) clean.
_ZERO_WIDTH_RE = re.compile("[\u200b\u200c\u200d\ufeff]")

# Dutch/EU surname particles (tussenvoegsels), restricted to the forms that can
# precede the comma in an administrative "Surname, Firstname" rendering.
_NAME_PARTICLE = (
    r"(?:van|von|de|den|der|des|het|'t|te|ten|ter|op|in|uit|aan|bij|du|da|di|la|le|zu)"
)
_SURNAME = r"[A-Z][\w'’\-]+"
# Matches the surname block to the LEFT of a detected given name, in both
# orderings seen in practice:
#   "Ginkel van, Nick"        → Dutch admin style, particle before the comma
#   "Leyen, von der, Ursula"  → German/EU style, particle in its own comma group
_SURNAME_PREFIX_RE = re.compile(
    rf"(?:({_SURNAME})(?:\s+{_NAME_PARTICLE})*,\s*"
    rf"(?:{_NAME_PARTICLE}(?:\s+{_NAME_PARTICLE})*,\s*)?)$"
)

# Filename-shaped tokens (no spaces — a space-tolerant pattern would swallow
# whole sentences ending in ".pdf"). Used to find company names glued into
# document names by separators the deny-list cannot cross.
_FILENAME_RE = re.compile(
    r"\b[\w&()\-]+\.(?:zip|pdf|xml|xlsx|xls|docx|doc|csv|txt|pptx|ppt|vsdx"
    r"|msg|eml|json|png|jpe?g)\b",
    re.IGNORECASE,
)
_FILENAME_SPLIT_RE = re.compile(r"[_\-.\s]+")

# Trailing characters spaCy tends to swallow into an entity span.
_TRAILING_PUNCT = " \t-–—|,;:"


# ── Rules pass ────────────────────────────────────────────────────────────────


def load_rules(path: Path) -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def compile_rules(rules: dict):
    """Compile the regex pass. `ignorecase:` is per rule (default True, which is
    the historical behaviour); POSTAL_CODE and IBAN set it False because their
    trailing [A-Z]{2} otherwise matches ordinary Dutch words — '3863 en' was
    being redacted as a postcode."""
    compiled = [
        (
            item["type"],
            re.compile(
                item["pattern"],
                re.IGNORECASE if item.get("ignorecase", True) else 0,
            ),
            # Materialised here rather than per call: the replacement depends
            # only on the rule.
            item.get("replacement", "[REDACTED:{type}]").format(type=item["type"]),
        )
        for item in rules.get("regex_patterns", [])
    ]
    blocklist = rules.get("blocklist", [])
    return compiled, blocklist


def _blocklist_term_sets(blocklist) -> tuple[frozenset[str], frozenset[str]]:
    """Lower-cased blocklist terms, plus the multi-word subset. Build-time only —
    see Sanitiser."""
    terms = {
        str(e.get("term", "")).strip().lower()
        for e in (blocklist or [])
        if e.get("term")
    }
    terms.discard("")
    return frozenset(terms), frozenset(t for t in terms if " " in t)


def _redact_filenames(
    text: str, terms: frozenset[str], multiword: frozenset[str],
    paragraph_idx, log: list,
) -> str:
    """Redact the WHOLE filename when any part of it is a blocklisted term.

    Company names hide inside document names — `Acme_Globex.pdf`,
    `20250506-IT-GLOBEX-EIB.pptx`. The blocklist recognizer does find those
    names (our custom boundary is "not a letter or digit", so it crosses
    underscores), but it would redact only the name and leave the surrounding
    date, project code and extension standing. A filename is a unit: the
    remaining fragments still identify the document, so the whole token goes.

    Splitting on separators and comparing whole parts — rather than substring
    matching — keeps short terms like "C4" from firing inside unrelated names.
    Generic by construction: every term added to the blocklist is covered
    inside filenames too, with no per-company rule."""
    if not terms:
        return text

    def _replace(m: re.Match) -> str:
        token = m.group(0)
        lowered = token.lower()
        parts = {p for p in _FILENAME_SPLIT_RE.split(lowered) if p}
        if parts & terms or any(t in lowered for t in multiword):
            log.append(
                {
                    "pass": "rule",
                    "type": "FILE",
                    "value": token,
                    "paragraph": paragraph_idx,
                }
            )
            return "[REDACTED:FILE]"
        return token

    return _FILENAME_RE.sub(_replace, text)


def apply_rules_to_text(
    text: str, sanitiser: Sanitiser, paragraph_idx, log: list
) -> str:
    """Apply the deterministic regex pass to one string. Mutates log.

    Blocklist terms are not substituted here — that moved to the recognizers in
    the Presidio pass — but the blocklist IS used to spot company names embedded
    in filenames (see _redact_filenames)."""
    text = _redact_filenames(
        text, sanitiser.blocklist_terms, sanitiser.blocklist_multiword,
        paragraph_idx, log,
    )
    for rtype, pattern, replacement in sanitiser.compiled:
        # finditer, not findall: findall returns the capture GROUP when the
        # pattern has one, so the PHONE rule logged its "(\+31|0031|0)" group —
        # an audit trail full of `"value": "0"`. group(0) is the real match.
        matches = [m.group(0) for m in pattern.finditer(text)]
        if matches:
            for value in matches:
                log.append(
                    {
                        "pass": "rule",
                        "type": rtype,
                        "value": value,
                        "paragraph": paragraph_idx,
                    }
                )
            text = pattern.sub(replacement, text)
    return text


# ── Presidio pass ─────────────────────────────────────────────────────────────


def _build_custom_recognizers(rules: dict) -> list:
    """Build the custom recognizers we register with Presidio.

    Three categories:
      (a) NL_BSN with elfproef validation — supersedes the BSN regex.
      (b) `custom_recognizers:` from the rules YAML — one pattern recognizer per
          entry ({name, type, regex, score}), e.g. a customer-number format.
      (c) One recognizer per redaction type in the YAML blocklist.

    All three are "our own" recognizers: their entity types are passthrough
    entities, which is what lets them win over `allow_patterns`.

    Each recognizer's `supported_entity` is the redaction taxonomy label
    that ends up in the [REDACTED:<TYPE>] marker, so no extra mapping is
    needed in apply_presidio_to_text."""
    from presidio_analyzer import Pattern, PatternRecognizer

    recognizers: list = []

    # (a) BSN with elfproef
    def _elfproef(text: str) -> bool:
        digits = re.sub(r"\D", "", text)
        if len(digits) != 9:
            return False
        ds = [int(d) for d in digits]
        return (sum((9 - i) * ds[i] for i in range(8)) - ds[8]) % 11 == 0

    class BsnRecognizer(PatternRecognizer):
        def validate_result(self, pattern_text):
            return _elfproef(pattern_text)

    recognizers.append(
        BsnRecognizer(
            supported_entity="BSN",
            supported_language="nl",
            patterns=[Pattern(name="BSN", regex=r"\b\d{9}\b", score=0.5)],
            name="nl_bsn_elfproef",
        )
    )

    # (b) Custom pattern recognizers from the rules YAML. A malformed entry is a
    # configuration error, not something to skip silently: a missing customer-
    # number pattern would quietly stop redacting customer numbers.
    for i, entry in enumerate(rules.get("custom_recognizers") or []):
        missing = [k for k in ("name", "type", "regex") if not entry.get(k)]
        if missing:
            raise ValueError(
                f"custom_recognizers[{i}] is missing {', '.join(missing)}: {entry!r}"
            )
        recognizers.append(
            PatternRecognizer(
                supported_entity=str(entry["type"]),
                supported_language="nl",
                patterns=[
                    Pattern(
                        name=str(entry["name"]),
                        regex=str(entry["regex"]),
                        score=float(entry.get("score", 0.9)),
                    )
                ],
                name=f"custom_{entry['name']}",
            )
        )

    # (c) Blocklist → one recognizer per redaction type.
    recognizers.extend(_blocklist_recognizers(rules.get("blocklist", [])))

    return recognizers


def _blocklist_recognizers(entries, name: str | None = None) -> list:
    """One PatternRecognizer per redaction type in `entries` ({term, type}).

    Deliberately NOT Presidio's `deny_list=`: that builds boundaries out of
    `\\W`, and `_` is a WORD character, so "Acme_Globex.pdf" and
    "30-11-2024_EIB" never matched while the hyphenated
    "20250506-IT-GLOBEX-EIB" did — inconsistent redaction of the same name in
    the same document. We build the same alternation with a boundary of
    "not a letter or digit" instead, so underscores separate terms as a
    reader would expect. Longest-first so "SAP C/4HANA" wins over "C/4HANA".

    The recognizer name in the audit log is `blocklist_<TYPE>`, or `name` when
    given (used to tell terms added at review time apart)."""
    from presidio_analyzer import Pattern, PatternRecognizer

    by_type: dict[str, list[str]] = {}
    for entry in entries or []:
        term = entry.get("term")
        rtype = entry.get("type")
        if not term or not rtype:
            continue
        by_type.setdefault(rtype, []).append(str(term))
    recognizers = []
    for rtype, terms in by_type.items():
        alternation = "|".join(
            re.escape(t) for t in sorted(terms, key=len, reverse=True)
        )
        recognizers.append(
            PatternRecognizer(
                supported_entity=rtype,
                supported_language="nl",
                patterns=[
                    Pattern(
                        name=f"blocklist_{rtype}",
                        regex=(
                            r"(?:^|(?<=[^A-Za-z0-9]))"
                            rf"(?:{alternation})"
                            r"(?:(?=[^A-Za-z0-9])|$)"
                        ),
                        # 1.0 so an enumerated term always beats a statistical
                        # spaCy hit (0.85) in overlap resolution and keeps its
                        # precise label.
                        score=1.0,
                    )
                ],
                name=name or f"blocklist_{rtype}",
            )
        )
    return recognizers


def _expand_surname(text: str, start: int, allow_list: frozenset[str]) -> int:
    """Widen a detected given-name span leftwards over its surname block.

    Dutch (and EU) administration writes people surname-first:
    "Ginkel van, Nick", "Leyen, von der, Ursula". spaCy tags only the trailing
    given name, so without this the surname survives redaction — the single
    biggest leak class in Dutch business documents.

    Returns the new start offset, or `start` unchanged when the text to the left
    is not a surname block. An allow-listed surname never expands, which is what
    keeps ordinary comma lists ("Proces, Werkinstructie") intact when spaCy
    mistakes the second item for a person."""
    m = _SURNAME_PREFIX_RE.search(text, 0, start)
    if not m:
        return start
    if m.group(1) in allow_list:
        return start
    return m.start()


def apply_presidio_to_text(
    text: str,
    sanitiser: Sanitiser,
    paragraph_idx,
    log: list,
    deterministic_only: bool = False,
) -> str:
    """Run Presidio analyzer over `text`, substitute [REDACTED:<TYPE>] markers
    right-to-left so char offsets stay valid, log every replacement.

    Skips results that:
      - have a built-in entity name not in _PRESIDIO_LABELS AND not in
        `passthrough_entities` (i.e. not from a recognizer we registered),
      - are ≤2 chars (false positives on initials, single letters),
      - overlap (even partially) an existing [REDACTED:…] marker,
      - match one of `allow_patterns` (e.g. Jira/TestRail issue keys, which are
        ALM references we deliberately preserve for traceability),
      - are a URL without a scheme or www. host — Presidio's URL recognizer
        otherwise matches ordinary filenames ("versie.docx" → "versie.do",
        .do being a real TLD).

    `allow_list` is additionally handed to Presidio itself, which filters exact
    matches after all other stages.

    NAME candidates are widened leftwards over a surname block first (see
    _expand_surname), then overlaps are resolved greedily: highest score wins,
    ties broken by longer span, and lower-ranked overlapping spans are dropped.
    Prevents double-substitution when (e.g.) BSN and DATE_TIME both match the
    same 9-digit run, and lets an expanded "Leyen, von der, Ursula" absorb the
    inner "von der" hit.
    """
    if not text.strip():
        return text

    try:
        results = sanitiser.analyzer.analyze(
            text=text,
            language="nl",
            entities=list(sanitiser.entities) or None,
            score_threshold=sanitiser.score_threshold,
            allow_list=list(sanitiser.allow_list) or None,
            ad_hoc_recognizers=list(sanitiser.extra_recognizers) or None,
        )
    except Exception as exc:  # noqa: BLE001 — never crash on a single piece
        log.append(
            {
                "pass": "presidio",
                "type": "ERROR",
                "value": str(exc),
                "paragraph": paragraph_idx,
            }
        )
        return text

    if not results:
        return text

    markers = list(_REDACTED_MARKER_RE.finditer(text))

    candidates: list[tuple[int, int, str, str, str, float]] = []
    for r in results:
        # Map built-in entities; custom recognizers (BSN, REF, blocklist types)
        # already carry the redaction-taxonomy label directly. Anything else
        # (e.g. DATE_TIME, CREDIT_CARD, US_SSN) is dropped — we don't redact it.
        explicit = False
        if r.entity_type in _PRESIDIO_LABELS:
            if deterministic_only:
                continue  # headings: enumerated terms only, no statistical NER
            rtype = _PRESIDIO_LABELS[r.entity_type]
        elif r.entity_type in sanitiser.passthrough_entities:
            rtype = r.entity_type
            explicit = True
        else:
            continue

        # ── Normalise the span FIRST, then judge it. Every predicate below is a
        # function of the final span, so none of them depends on its position in
        # this list — the allow-pattern guard in particular used to test the
        # untrimmed value and could never match a span that had run onto
        # punctuation.
        start, end = r.start, r.end
        if rtype == "NAME":
            start = _expand_surname(text, start, sanitiser.allow_set)
        # spaCy routinely runs a span onto the punctuation that follows it
        # ("Ginkel van, Nick —"), which would delete that punctuation from the
        # document. Give it back.
        end = start + len(text[start:end].rstrip(_TRAILING_PUNCT))
        value = text[start:end]

        if len(value.strip()) <= 2:
            continue
        if rtype == "URL" and "://" not in value and not value.lower().startswith("www."):
            continue
        # Precedence: allow_patterns tame the statistical model, they never
        # override one of our own deliberate recognizers. Without this the ALM
        # issue-key pattern ([A-Z][A-Z0-9]{1,9}-\d+) would also un-redact the
        # customer number VT-123456 (a typical custom_recognizers entry), which
        # is exactly what it must catch.
        if not explicit and any(p.fullmatch(value) for p in sanitiser.allow_patterns):
            continue
        if any(m.start() < end and start < m.end() for m in markers):
            continue
        # recognition_metadata is a dict. Until v0.2.0 this was read with
        # getattr(), which always fell back to the entity type, so the report's
        # `recognizer` field never named the recognizer.
        metadata = getattr(r, "recognition_metadata", None) or {}
        recognizer_name = metadata.get("recognizer_name") or r.entity_type
        candidates.append((start, end, value, rtype, recognizer_name, r.score))

    if not candidates:
        return text

    # Overlap resolution: keep highest-score candidate, drop any that overlap.
    # Ties break on span length — spaCy emits a flat 0.85 for every NER hit, so
    # without this an expanded surname and the given name inside it would resolve
    # in arbitrary order.
    candidates.sort(key=lambda c: (c[5], c[1] - c[0]), reverse=True)
    kept: list[tuple[int, int, str, str, str, float]] = []
    for c in candidates:
        start, end = c[0], c[1]
        if any(k[0] < end and start < k[1] for k in kept):
            continue
        kept.append(c)

    # Substitute right-to-left so offsets stay valid as we replace.
    kept.sort(key=lambda c: c[0], reverse=True)
    result = text
    for start, end, value, rtype, recognizer_name, score in kept:
        log.append(
            {
                "pass": "presidio",
                "type": rtype,
                "value": value,
                "paragraph": paragraph_idx,
                "recognizer": recognizer_name,
                "score": round(float(score), 3),
            }
        )
        result = result[:start] + f"[REDACTED:{rtype}]" + result[end:]
    return result


# ── Public sanitiser API (reusable from non-DOCX callers, e.g. LLM pipeline) ──


@dataclass
class Sanitiser:
    """Reusable holder: compiled regexes, blocklist, optional Presidio analyzer.

    Build once with build_sanitiser(); pass to sanitise_blocks() for each batch.
    The Presidio analyzer initialisation (spaCy nl_core_news_lg + recognizer
    registry) takes a couple of seconds — never do it per call.

    `blocklist` terms ride into Presidio as recognizers at build time, but the
    field is NOT inert: `_redact_filenames` uses the derived `blocklist_terms` /
    `blocklist_multiword` sets to catch company names embedded in filenames.

    `passthrough_entities` is the set of custom-recognizer entity names whose
    Presidio results pass through to redaction verbatim (BSN, REF, and every
    blocklist type). Anything not in this set AND not in _PRESIDIO_LABELS
    is dropped — that's how we ignore builtins like DATE_TIME we don't want
    to redact.

    `allow_list` / `allow_patterns` are the precision valve: exact terms and
    regexes that must never be redacted (domain vocabulary, ALM tooling and its
    issue keys). Both come from the rules YAML.

    Everything below `allow_patterns` is **derived at build time** from the
    fields above. It lives here because the sanitiser runs over every paragraph
    of a document and every piece of a source pool — rebuilding these sets per
    call is work that scales with document size for no gain."""

    compiled: list
    blocklist: list
    analyzer: object | None = None
    score_threshold: float = _DEFAULT_SCORE_THRESHOLD
    passthrough_entities: frozenset[str] = frozenset()
    allow_list: tuple[str, ...] = ()
    allow_patterns: tuple = ()
    # derived
    blocklist_terms: frozenset[str] = frozenset()
    blocklist_multiword: frozenset[str] = frozenset()
    allow_set: frozenset[str] = frozenset()
    entities: tuple[str, ...] = ()
    # Blocklist recognizers added after build (extend_blocklist). Passed to each
    # analyze() call as ad-hoc recognizers, so the shared analyzer's registry is
    # never mutated and the sanitiser extend_blocklist() was called on is unchanged.
    extra_recognizers: tuple = ()


REVIEW_RECOGNIZER = "doc_sanitiser_review"


def _merge_blocklist(rules: dict, extra) -> dict:
    """Return a copy of `rules` with `extra` blocklist entries appended (terms
    already present are skipped) and removed from `allow_list`: a term the user
    explicitly asked to redact beats a generic allow-list entry."""
    extra = list(extra or [])
    if not extra:
        return rules
    rules = dict(rules)
    existing = [e for e in (rules.get("blocklist") or [])]
    seen = {str(e.get("term", "")).lower() for e in existing}
    added = [e for e in extra if str(e["term"]).lower() not in seen]
    rules["blocklist"] = existing + added
    drop = {str(e["term"]).lower() for e in extra}
    rules["allow_list"] = [
        t for t in (rules.get("allow_list") or []) if str(t).lower() not in drop
    ]
    return rules


def build_sanitiser(
    rules_path: Path = DEFAULT_RULES,
    use_ner: bool = True,
    extra_blocklist: list[dict] | None = None,
) -> Sanitiser:
    """Build a Sanitiser. `use_ner=True` constructs the Presidio analyzer
    (which internally loads spaCy nl_core_news_lg); set False for rules-only.

    `extra_blocklist` ({term, type} dicts, e.g. from `load_blocklist_file`) is
    merged into the rules' blocklist, so those terms get the same word
    boundaries and whole-filename redaction as terms in the YAML. Note the
    blocklist itself is applied by the Presidio pass: with `use_ner=False` only
    the filename redaction uses it."""
    rules = _merge_blocklist(load_rules(rules_path), extra_blocklist)
    compiled, blocklist = compile_rules(rules)
    score_threshold = float(
        (rules.get("presidio") or {}).get(
            "score_threshold", _DEFAULT_SCORE_THRESHOLD
        )
    )
    allow_list = tuple(rules.get("allow_list") or ())
    allow_patterns = tuple(
        re.compile(p) for p in (rules.get("allow_patterns") or ())
    )
    analyzer = None
    passthrough_entities: frozenset[str] = frozenset()
    if use_ner:
        from presidio_analyzer import AnalyzerEngine
        from presidio_analyzer.nlp_engine import NlpEngineProvider

        provider = NlpEngineProvider(
            nlp_configuration={
                "nlp_engine_name": "spacy",
                "models": [
                    {"lang_code": "nl", "model_name": SPACY_MODEL},
                ],
            }
        )
        analyzer = AnalyzerEngine(
            nlp_engine=provider.create_engine(),
            supported_languages=["nl"],
        )
        custom = _build_custom_recognizers(rules)
        for recognizer in custom:
            analyzer.registry.add_recognizer(recognizer)
        passthrough_entities = frozenset(r.supported_entities[0] for r in custom)
    terms, multiword = _blocklist_term_sets(blocklist)
    return Sanitiser(
        compiled=compiled,
        blocklist=blocklist,
        analyzer=analyzer,
        score_threshold=score_threshold,
        passthrough_entities=passthrough_entities,
        allow_list=allow_list,
        allow_patterns=allow_patterns,
        blocklist_terms=terms,
        blocklist_multiword=multiword,
        allow_set=frozenset(allow_list),
        # Ask Presidio for exactly the entities we can act on. Without this it
        # takes the all_fields path and runs recognizers (CRYPTO, DATE_TIME,
        # MEDICAL_LICENSE, …) whose results the candidate loop discards anyway.
        entities=tuple(sorted(set(_PRESIDIO_LABELS) | passthrough_entities)),
    )


def extend_blocklist(sanitiser: Sanitiser, entries: list[dict]) -> Sanitiser:
    """Return a copy of `sanitiser` that also redacts `entries` ({term, type}),
    without reloading spaCy (which takes seconds).

    The new terms behave like YAML blocklist terms — same boundaries, score 1.0,
    whole-filename redaction, removed from the allow-list — and their log entries
    carry `recognizer == REVIEW_RECOGNIZER`. Requires the Presidio analyzer
    (the blocklist is applied by that pass)."""
    if sanitiser.analyzer is None:
        raise ValueError("extend_blocklist needs the Presidio analyzer (use_ner=True)")
    known = set(sanitiser.blocklist_terms)
    new = []
    for e in entries or []:
        key = str(e["term"]).strip().lower()
        if key and key not in known:
            known.add(key)
            new.append({"term": str(e["term"]).strip(), "type": str(e["type"])})
    if not new:
        return sanitiser
    blocklist = list(sanitiser.blocklist) + new
    recognizers = _blocklist_recognizers(new, name=REVIEW_RECOGNIZER)
    types = {r.supported_entities[0] for r in recognizers}
    drop = {e["term"].lower() for e in new}
    allow_list = tuple(t for t in sanitiser.allow_list if str(t).lower() not in drop)
    terms, multiword = _blocklist_term_sets(blocklist)
    return dataclasses.replace(
        sanitiser,
        blocklist=blocklist,
        passthrough_entities=sanitiser.passthrough_entities | types,
        allow_list=allow_list,
        allow_set=frozenset(allow_list),
        blocklist_terms=terms,
        blocklist_multiword=multiword,
        entities=tuple(sorted(set(sanitiser.entities) | types)),
        extra_recognizers=tuple(sanitiser.extra_recognizers) + tuple(recognizers),
    )


def _sanitise_text(
    text: str, sanitiser: Sanitiser, where, rule_log: list, ner_log: list,
    deterministic_only: bool = False,
) -> str:
    """The one place both passes are sequenced. Every caller — the string API,
    the DOCX paragraph loop and the core-properties pass — goes through here, so
    zero-width normalisation and pass ordering cannot drift between them."""
    if not text:
        return text
    text = _ZERO_WIDTH_RE.sub("", text)
    out = apply_rules_to_text(text, sanitiser, where, rule_log)
    if sanitiser.analyzer is not None:
        out = apply_presidio_to_text(
            out, sanitiser, where, ner_log, deterministic_only=deterministic_only
        )
    return out


def sanitise_text(
    text: str, sanitiser: Sanitiser, where: str = "text",
    deterministic_only: bool = False,
) -> tuple[str, list[dict]]:
    """One-shot string sanitisation. Returns sanitised text + combined audit log.

    Use for inputs that are already plain strings (e.g. SourceContent.content).

    `deterministic_only` is the string-API counterpart of what `process_doc`
    already does for DOCX headings via `_is_heading`: enumerated blocklist terms,
    BSN and REF still fire, statistical NER does not. Pass it for heading-like
    input so the two paths behave the same — see `_is_heading` for the trade-off."""
    rule_log: list = []
    ner_log: list = []
    out = _sanitise_text(
        text, sanitiser, where, rule_log, ner_log,
        deterministic_only=deterministic_only,
    )
    return out, rule_log + ner_log


def sanitise_blocks(
    blocks: list[ContentBlock],
    sanitiser: Sanitiser,
    where_prefix: str = "block",
) -> tuple[list[ContentBlock], list[dict]]:
    """Return sanitised copies of ContentBlocks + a combined audit log.

    Each block's text, headers, and table cells are passed through the rules pass
    and (if loaded) the NER pass. Inputs are not mutated — copies are produced
    with dataclasses.replace. The audit log has the same shape as process_doc()."""
    rule_log: list = []
    ner_log: list = []
    out: list[ContentBlock] = []

    for idx, block in enumerate(blocks):
        where = f"{where_prefix}[{idx}]"
        new_text = _sanitise_text(block.text, sanitiser, where, rule_log, ner_log)
        new_headers = [
            _sanitise_text(h, sanitiser, f"{where}.header[{i}]", rule_log, ner_log)
            for i, h in enumerate(block.headers)
        ]
        new_rows = [
            [
                _sanitise_text(
                    cell, sanitiser, f"{where}.row[{r}].col[{c}]", rule_log, ner_log
                )
                for c, cell in enumerate(row)
            ]
            for r, row in enumerate(block.rows)
        ]
        out.append(
            dataclasses.replace(
                block,
                text=new_text,
                headers=new_headers,
                rows=new_rows,
            )
        )

    return out, rule_log + ner_log


# ── DOCX traversal + in-place edit ────────────────────────────────────────────


def iter_docx_paragraphs(doc):
    """Yield every paragraph: body, tables, headers, footers."""
    for p in doc.paragraphs:
        yield p
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                for p in cell.paragraphs:
                    yield p
    for section in doc.sections:
        for p in section.header.paragraphs:
            yield p
        for p in section.footer.paragraphs:
            yield p


_iter_paragraphs = iter_docx_paragraphs  # deprecated alias, kept for one version


def _replace_paragraph_text(paragraph, new_text: str) -> None:
    """Replace paragraph text in-place. Collapses runs to the first run on change,
    which preserves the paragraph's style but loses sub-run formatting variations
    (e.g. a bolded first name inside an otherwise plain sentence). Documented
    limitation; matters only for paragraphs that actually had a redaction."""
    if not paragraph.runs:
        if new_text.strip():
            paragraph.add_run(new_text)
        return
    paragraph.runs[0].text = new_text
    for run in paragraph.runs[1:]:
        run.text = ""


_HEADING_STYLE_PREFIXES = ("Heading", "Kop", "Title", "TOC", "Caption")

# Word "core" document properties (docProps/core.xml). The Word AUTHOR / TITLE /
# KEYWORDS field codes render the values of these properties at display time, so
# redacting them here propagates to anywhere those fields are inserted in the body.
_CORE_PROPS_TO_SANITISE = (
    "author",
    "last_modified_by",
    "title",
    "subject",
    "keywords",
    "comments",
    "category",
)

# Person-identifying core properties get *blanket* redaction — partial NER on
# forms like "Jansen, Piet" misses the surname and leaks the identity. For a
# field whose entire purpose is to name a person, full-field redaction is the
# safer compliance default.
_CORE_PROPS_BLANKET_NAME = ("author", "last_modified_by")


def _is_heading(paragraph) -> bool:
    """Headings / titles / TOC entries are dense with capitalised section labels
    that spaCy (the engine underlying Presidio) mis-tags as PERSON / ORG.

    These run Presidio in `deterministic_only` mode: enumerated blocklist terms,
    BSN and REF still fire, statistical NER does not. Skipping the pass outright
    (the behaviour before the blocklist moved into Presidio) silently exempted
    headings from the blocklist — a heading like
    "S5 – Globex afgerond en doorzetten naar Initech" came through intact
    while the same names were redacted in the body."""
    try:
        name = paragraph.style.name
    except AttributeError:
        return False
    return any(name.startswith(prefix) for prefix in _HEADING_STYLE_PREFIXES)


def _sanitise_core_properties(
    doc, sanitiser: Sanitiser, rule_log: list, ner_log: list
) -> None:
    """Redact MS Word document properties (author, last_modified_by, title, …).

    These render through field codes like { AUTHOR } anywhere they appear in the
    body, so leaving them as-is leaks the original author even when every body
    paragraph is sanitised."""
    props = doc.core_properties
    for attr in _CORE_PROPS_TO_SANITISE:
        original = getattr(props, attr, "") or ""
        if not isinstance(original, str) or not original.strip():
            continue
        where = f"core:{attr}"

        if attr in _CORE_PROPS_BLANKET_NAME:
            new_text = "[REDACTED:NAME]"
            rule_log.append(
                {"pass": "rule", "type": "NAME", "value": original, "paragraph": where}
            )
        else:
            new_text = _sanitise_text(original, sanitiser, where, rule_log, ner_log)

        if new_text != original:
            try:
                setattr(props, attr, new_text)
            except (AttributeError, ValueError, TypeError):
                # Some properties are read-only on certain templates; log and skip.
                pass


def _sanitise_paragraphs(
    items, write, sanitiser: Sanitiser, rule_log: list, ner_log: list
) -> None:
    """The one paragraph loop shared by DOCX and PPTX. `items` yields
    (paragraph, where, deterministic_only); `write(paragraph, text)` is the
    format's in-place writer.

    "Changed" is judged against the zero-width-stripped original: `_sanitise_text`
    strips those for every caller, and stripping an invisible spacer alone is
    not worth collapsing a paragraph's runs."""
    for p, where, deterministic_only in items:
        original = p.text
        if not original:
            continue
        new_text = _sanitise_text(
            original, sanitiser, where, rule_log, ner_log,
            deterministic_only=deterministic_only,
        )
        if new_text != _ZERO_WIDTH_RE.sub("", original):
            write(p, new_text)


def process_doc(doc, sanitiser: Sanitiser) -> tuple[list, list]:
    """Run rules + Presidio passes over the whole DOCX in place.

    Returns (rule_log, ner_log) — `ner_log` keeps its name for back-compat
    with the report builder; entries now carry `pass: "presidio"`."""
    rule_log: list = []
    ner_log: list = []

    # 1. Body, tables, headers/footers
    items = ((p, idx, _is_heading(p)) for idx, p in enumerate(iter_docx_paragraphs(doc)))
    _sanitise_paragraphs(items, _replace_paragraph_text, sanitiser, rule_log, ner_log)

    # 2. Document metadata (Word field values: AUTHOR, TITLE, …)
    _sanitise_core_properties(doc, sanitiser, rule_log, ner_log)

    return rule_log, ner_log


# ── PPTX traversal + in-place edit ────────────────────────────────────────────

_PPTX_TITLE_TYPES = (PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE)


def _is_pptx_title(shape) -> bool:
    """The pptx twin of `_is_heading`: a slide title runs `deterministic_only`
    (blocklist, BSN, REF fire; statistical NER does not) for the same reason a
    Word heading does — short capitalised labels that spaCy mis-tags."""
    return shape.is_placeholder and shape.placeholder_format.type in _PPTX_TITLE_TYPES


def _iter_shape_paragraphs(shapes, where: str):
    """Yield (paragraph, where, is_title) for a shape tree, recursing into groups."""
    for shape in shapes:
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            yield from _iter_shape_paragraphs(shape.shapes, where)
            continue
        if shape.has_text_frame:
            is_title = _is_pptx_title(shape)
            for p in shape.text_frame.paragraphs:
                yield p, where, is_title
        if shape.has_table:
            for row in shape.table.rows:
                for cell in row.cells:
                    for p in cell.text_frame.paragraphs:
                        yield p, f"{where}:table", False


def iter_pptx_paragraphs(prs):
    """Yield (paragraph, where, is_title) for every text-bearing paragraph:
    slides (incl. grouped shapes and table cells), speaker notes, and the slide
    masters/layouts — footer text such as a company name usually lives there.

    Not reached: chart data/labels, SmartArt, slide comments, embedded OLE."""
    for n, slide in enumerate(prs.slides, start=1):
        yield from _iter_shape_paragraphs(slide.shapes, f"slide{n}")
        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame
            if notes is not None:  # notes body placeholder can be deleted
                for p in notes.paragraphs:
                    yield p, f"slide{n}:notes", False
    for m, master in enumerate(prs.slide_masters, start=1):
        yield from _iter_shape_paragraphs(master.shapes, f"master{m}")
        for k, layout in enumerate(master.slide_layouts, start=1):
            yield from _iter_shape_paragraphs(layout.shapes, f"master{m}:layout{k}")


_iter_pptx_paragraphs = iter_pptx_paragraphs  # deprecated alias, kept for one version


def _replace_pptx_paragraph_text(paragraph, new_text: str) -> None:
    """PPTX counterpart of `_replace_paragraph_text`.

    python-pptx reports a line break (<a:br/>) as "\\v" in `paragraph.text`, and
    `run.text = "…\\v…"` would escape it to a literal "_x000B_". The paragraph's
    own `text` setter does it right (clears runs/breaks/fields, emits real
    <a:br/>), but with default formatting — so re-apply the first run's rPr to
    every new run and break. Same run-collapse limitation as DOCX; a field such
    as a slide number becomes static text, only in a redacted paragraph."""
    p = paragraph._p
    first_r = p.find(qn("a:r"))
    rpr = first_r.find(qn("a:rPr")) if first_r is not None else None

    paragraph.text = new_text

    if rpr is not None:
        for el in p.iterchildren(qn("a:r"), qn("a:br")):
            old = el.find(qn("a:rPr"))
            if old is not None:
                el.remove(old)
            el.insert(0, copy.deepcopy(rpr))


def process_pptx(prs, sanitiser: Sanitiser) -> tuple[list, list]:
    """Run rules + Presidio passes over a whole PPTX in place (the twin of
    `process_doc`). Log entries carry a readable location (`slide3`,
    `slide3:table`, `slide3:notes`, `master1:layout2`) in their `paragraph` key."""
    rule_log: list = []
    ner_log: list = []

    _sanitise_paragraphs(
        iter_pptx_paragraphs(prs), _replace_pptx_paragraph_text,
        sanitiser, rule_log, ner_log,
    )
    # Same property set as Word: python-pptx exposes an identical core_properties.
    _sanitise_core_properties(prs, sanitiser, rule_log, ner_log)

    return rule_log, ner_log


# Input suffix → (loader, processor). The output keeps the input's suffix.
_FORMATS = {
    ".docx": (Document, process_doc),
    ".pptx": (Presentation, process_pptx),
}


# ── Report + terminal helpers ─────────────────────────────────────────────────


def build_report(
    input_path: Path, output_path: Path, rule_log: list, ner_log: list
) -> dict:
    counts: dict[str, int] = {}
    for entry in rule_log + ner_log:
        t = entry.get("type", "UNKNOWN")
        counts[t] = counts.get(t, 0) + entry.get("count", 1)
    return {
        "report_version": 2,
        "input": str(input_path),
        "output": str(output_path),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "counts": dict(sorted(counts.items())),
        "summary": {
            "rule_based": len(rule_log),
            "presidio_based": len(ner_log),
            "total": len(rule_log) + len(ner_log),
        },
        "log": rule_log + ner_log,
    }


def _fmt_counts(log: list) -> str:
    by_type: dict[str, int] = {}
    for e in log:
        t = e.get("type", "?")
        by_type[t] = by_type.get(t, 0) + e.get("count", 1)
    return " · ".join(f"{k}: {v}" for k, v in sorted(by_type.items()))


def _fmt_size(path: Path) -> str:
    n = path.stat().st_size
    return f"{n / 1024:.1f} KB" if n < 1_048_576 else f"{n / 1_048_576:.2f} MB"


# ── CLI ───────────────────────────────────────────────────────────────────────


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Sanitise a DOCX or PPTX for AVG/GDPR + Wbke compliance (offline).",
    )
    parser.add_argument("input", type=Path, help="Path to the input .docx or .pptx")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("output"),
        help="Output directory (default: ./output)",
    )
    parser.add_argument(
        "--rules",
        type=Path,
        default=DEFAULT_RULES,
        help="Rules YAML (default: the packaged generic rules)",
    )
    parser.add_argument(
        "--no-presidio",
        action="store_true",
        help="Skip the Presidio analyzer pass (rules-only)",
    )
    parser.add_argument(
        "--no-ner",
        action="store_true",
        help="Deprecated alias for --no-presidio (kept for back-compat)",
    )
    parser.add_argument(
        "--report", action="store_true", help="Also write a _cleaner_report.json"
    )
    parser.add_argument(
        "--blocklist",
        type=Path,
        action="append",
        default=[],
        metavar="FILE",
        help="Extra terms to redact, one per line (.md or .txt; 'term | TYPE' "
        "sets the label). Repeatable.",
    )
    parser.add_argument(
        "--review-proper-nouns",
        action="store_true",
        help="After sanitising, list the proper nouns still in the document and "
        "pick which to redact as well",
    )
    parser.add_argument(
        "--no-input",
        action="store_true",
        help="Never ask questions (for scripts); --review-proper-nouns then only "
        "lists the candidates",
    )
    args = parser.parse_args()
    skip_presidio = args.no_presidio or args.no_ner
    # Ask the optional questions only when a person is at the keyboard and the
    # flags didn't already answer them; a script or pipe never blocks.
    interactive = sys.stdin.isatty() and not args.no_input

    suffix = args.input.suffix.lower()
    if suffix not in _FORMATS:
        supported = ", ".join(_FORMATS)
        print(f"  ⚠️  Only {supported} is supported (got '{args.input.suffix}').")
        return 1
    load, process = _FORMATS[suffix]
    if not args.input.exists():
        print(f"  ⚠️  Not found: {args.input}")
        return 1

    args.output_dir.mkdir(parents=True, exist_ok=True)
    output_path = args.output_dir / f"{args.input.stem}_sanitised{suffix}"
    report_path = args.output_dir / f"{args.input.stem}_cleaner_report.json"

    print("\n── Document sanitiser ──")
    print(f"  Input  : {args.input}")

    blocklist_paths = list(args.blocklist)
    if not blocklist_paths and interactive:
        blocklist_paths = _ask_blocklist_path()
    try:
        extra = load_blocklist_files(blocklist_paths)
    except BlocklistFileError as exc:
        print(f"  ⚠️  {exc}")
        return 1
    if blocklist_paths:
        names = ", ".join(p.name for p in blocklist_paths)
        print(f"  Extra  : {len(extra)} term(s) from {names}")
        if skip_presidio and extra:
            print(
                "  ⚠️  --no-presidio: blacklist terms are only applied inside "
                "filenames. Drop --no-presidio to redact them in the text."
            )

    review = args.review_proper_nouns
    if review and skip_presidio:
        print("  ⚠️  --review-proper-nouns needs the language model; skipped with --no-presidio.")
        review = False
    elif not review and interactive and not skip_presidio:
        review = _ask_yes_no(
            "  After sanitising, review the proper nouns that are left? [y/N]: "
        )

    try:
        t_load = time.monotonic()
        sanitiser = build_sanitiser(
            args.rules, use_ner=not skip_presidio, extra_blocklist=extra
        )
    except ImportError as exc:
        print(f"  ⚠️  Presidio / spaCy not installed: {exc}")
        print("       • re-run with --no-presidio (rules-only), or")
        print("       • uv sync && python -m spacy download nl_core_news_lg")
        return 1
    except OSError:
        print(f"  ⚠️  spaCy model '{SPACY_MODEL}' not installed.")
        print(f"      Run: python -m spacy download {SPACY_MODEL}")
        return 1

    print(
        f"  Rules  : {args.rules.name}  ({len(sanitiser.compiled)} regex "
        f"· {len(sanitiser.blocklist)} blocklist "
        f"· {len(sanitiser.allow_list)} allow-list terms)"
    )
    if sanitiser.analyzer is not None:
        print(
            f"  Engine : Presidio + {SPACY_MODEL}  "
            f"(score≥{sanitiser.score_threshold:.2f}, loaded in {time.monotonic() - t_load:.1f}s)"
        )
    else:
        print("  Engine : skipped (--no-presidio)")

    print()
    t_start = time.monotonic()
    doc = load(args.input)
    rule_log, ner_log = process(doc, sanitiser)

    picked: list[str] = []
    if review:
        candidates = find_candidates(document_texts(doc), sanitiser)
        print()
        if args.no_input:
            prompt_selection(candidates, ask=_no_answer)
        else:
            picked = [c.term for c in prompt_selection(candidates)]
        if picked:
            # Re-run from the original file rather than patching the output: the
            # picked terms then also reach filenames, headings and properties
            # through exactly the same passes as every other blocklist term.
            sanitiser = extend_blocklist(
                sanitiser, [{"term": t, "type": DEFAULT_TYPE} for t in picked]
            )
            doc = load(args.input)
            rule_log, ner_log = process(doc, sanitiser)
            for entry in ner_log:
                if entry.get("recognizer") == REVIEW_RECOGNIZER:
                    entry["pass"] = "review"
        print()

    doc.save(output_path)

    review_log = [e for e in ner_log if e.get("pass") == "review"]
    presidio_log = [e for e in ner_log if e.get("pass") != "review"]
    print(
        f"  ✓ Pass 1 — rules        {len(rule_log):>3} redactions  ({_fmt_counts(rule_log) or '—'})"
    )
    if sanitiser.analyzer is not None:
        print(
            f"  ✓ Pass 2 — Presidio     {len(presidio_log):>3} redactions  ({_fmt_counts(presidio_log) or '—'})"
        )
    if picked:
        print(
            f"  ✓ Review — your picks   {len(review_log):>3} redactions  ({len(picked)} term(s))"
        )

    print()
    print(
        f"  ✓ Output: {output_path}  ({_fmt_size(output_path)}, {time.monotonic() - t_start:.1f}s)"
    )

    if args.report:
        report = build_report(args.input, output_path, rule_log, ner_log)
        report_path.write_text(
            json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        print(f"  ✓ Report: {report_path}")
    if picked:
        print()
        prompt_save(picked, args.output_dir / f"{args.input.stem}_blacklist.md")
    print()
    return 0


def document_texts(doc) -> list[str]:
    """The text of every paragraph `process_doc` / `process_pptx` visits, plus
    the free-text document properties — what the proper-noun review scans."""
    if hasattr(doc, "slides"):
        texts = [p.text for p, _where, _title in iter_pptx_paragraphs(doc)]
    else:
        texts = [p.text for p in iter_docx_paragraphs(doc)]
    props = doc.core_properties
    for attr in _CORE_PROPS_TO_SANITISE:
        if attr in _CORE_PROPS_BLANKET_NAME:
            continue
        value = getattr(props, attr, "") or ""
        if isinstance(value, str):
            texts.append(value)
    return [t for t in texts if t.strip()]


def _no_answer(_prompt: str) -> str:
    raise EOFError


def _ask_yes_no(prompt: str) -> bool:
    try:
        return input(prompt).strip().lower() in {"y", "yes", "j", "ja"}
    except EOFError:
        return False


def _ask_blocklist_path() -> list[Path]:
    """Ask for an optional blacklist file until a readable one is given or the
    answer is empty. Accepts a path dragged into the terminal (quoted, or with
    backslash-escaped spaces)."""
    while True:
        try:
            raw = input("  Blacklist file (.md/.txt) — path, or Enter to skip: ")
        except EOFError:
            return []
        raw = raw.strip().strip("\"'").replace("\\ ", " ")
        if not raw:
            return []
        path = Path(raw).expanduser()
        try:
            load_blocklist_file(path)
        except BlocklistFileError as exc:
            print(f"  ⚠️  {exc}")
            continue
        return [path]


if __name__ == "__main__":
    sys.exit(main())
