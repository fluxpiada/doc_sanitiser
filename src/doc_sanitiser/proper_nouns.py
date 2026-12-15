"""Find proper nouns that survived sanitising and let the user pick which to redact.

The statistical model misses names it has never seen — small companies, place
names, project and product names. This module lists every proper-noun-looking
term still left in the sanitised text, so a person can decide, term by term,
what else should go. Picked terms become extra blocklist entries
(`engine.extend_blocklist`) and can be saved as a blacklist file for next time.

Detection reuses the spaCy model the sanitiser already loaded. A token is a
candidate when spaCy tags it PROPN, or when it is capitalised (Title or ALL
CAPS) somewhere other than the start of a sentence — Dutch does not capitalise
ordinary nouns, so that is a strong hint on its own and catches names spaCy
tags as NOUN ("Belastingdienst"). Neighbouring candidates are grouped into one
term, across surname particles ("Jan de Vries"). Left out: anything inside a
[REDACTED:…] marker, allow-listed terms and patterns, terms already on the
blocklist, terms of 2 characters or fewer and terms containing digits.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from .blocklist_file import (
    DEFAULT_TYPE,
    BlocklistFileError,
    load_blocklist_file,
    save_blocklist_file,
)

_MARKER_RE = re.compile(r"\[REDACTED:[A-Z_-]+\]")
# Surname particles that may sit between two parts of one name. Not "in"/"op":
# those would glue "Jan in Rotterdam" into a single term.
_PARTICLES = frozenset({
    "van", "de", "der", "den", "het", "ten", "ter", "te", "'t",
    "von", "zu", "la", "le", "du", "del", "della", "di", "da", "dos",
})
_EXAMPLE_CONTEXT = 30
_ZERO_WIDTH_RE = re.compile("[\u200b\u200c\u200d\ufeff]")
# Placeholder prompts PowerPoint (and Word) put in every template, in English and
# Dutch. They live on slide masters/layouts, which are scanned for company names
# in footers, and would otherwise fill the list with "Master" and "Fifth level".
_BOILERPLATE_RE = re.compile(
    r"^(?:click to (?:edit|add)\b.*"
    r"|klik (?:hier )?om\b.*"
    r"|(?:second|third|fourth|fifth) level"
    r"|(?:tweede|derde|vierde|vijfde) niveau)$",
    re.IGNORECASE,
)
_SELECT_ALL = frozenset({"all", "alle", "a", "*"})
_SELECT_NONE = frozenset({"", "none", "geen", "n", "q"})


class ReviewUnavailable(RuntimeError):
    """Raised when the sanitiser has no spaCy model (built with use_ner=False)."""


@dataclass(frozen=True)
class Candidate:
    term: str
    count: int
    example: str


def _nlp(sanitiser):
    if sanitiser.analyzer is None:
        raise ReviewUnavailable(
            "proper-noun review needs the language model (not available with --no-presidio)"
        )
    return sanitiser.analyzer.nlp_engine.nlp["nl"]


def _is_candidate_token(tok) -> bool:
    text = tok.text
    # A name starts with a capital: this drops the lower-case words spaCy also
    # tags PROPN ("januari", "follow-up") and symbols such as "&".
    if not text[:1].isupper():
        return False
    if tok.pos_ == "PROPN":
        return True
    return (
        text.isalpha()
        and len(text) > 2
        and (text.istitle() or text.isupper())
        and not tok.is_sent_start
    )


def _groups(doc, blocked: list[tuple[int, int]]):
    """Yield (start_char, end_char) for each run of candidate tokens."""
    def inside_marker(tok) -> bool:
        s, e = tok.idx, tok.idx + len(tok)
        return any(ms < e and s < me for ms, me in blocked)

    run: list = []      # tokens of the current term
    pending: list = []  # particles after (or opening) a term; kept only if a name follows

    for tok in doc:
        is_particle = tok.text.lower() in _PARTICLES
        if not inside_marker(tok) and not is_particle and _is_candidate_token(tok):
            run.extend(pending)
            run.append(tok)
            pending = []
        elif not inside_marker(tok) and is_particle and (
            run or pending or (tok.text[0].isupper() and not tok.is_sent_start)
        ):
            # "Jan de Vries", and a capitalised particle opening a surname
            # mid-sentence ("met De Vries"); never "in de" before a place name.
            pending.append(tok)
        else:
            if run:
                yield run[0].idx, run[-1].idx + len(run[-1])
            run, pending = [], []
    if run:
        yield run[0].idx, run[-1].idx + len(run[-1])


def _example(text: str, start: int, end: int) -> str:
    left = max(0, start - _EXAMPLE_CONTEXT)
    right = min(len(text), end + _EXAMPLE_CONTEXT)
    for m in _MARKER_RE.finditer(text):  # never cut a [REDACTED:…] marker in half
        if m.start() < left < m.end():
            left = m.start()
        if m.start() < right < m.end():
            right = m.end()
    snippet = text[left:right]
    snippet = " ".join(snippet.split())
    return ("…" if left else "") + snippet + ("…" if right < len(text) else "")


def _excluded(term: str, sanitiser) -> bool:
    if len(term) <= 2 or any(ch.isdigit() for ch in term):
        return True
    lower = term.lower()
    if lower in sanitiser.blocklist_terms:
        return True
    if any(str(a).lower() == lower for a in sanitiser.allow_set):
        return True
    return any(p.fullmatch(term) for p in sanitiser.allow_patterns)


def find_candidates(texts: Iterable[str], sanitiser) -> list[Candidate]:
    """Proper-noun-looking terms in `texts` (normally the already-sanitised
    document), most frequent first."""
    nlp = _nlp(sanitiser)
    texts = [_ZERO_WIDTH_RE.sub("", t or "").strip() for t in texts]
    texts = [t for t in texts if t and not _BOILERPLATE_RE.match(t)]
    counts: dict[str, int] = {}
    examples: dict[str, str] = {}
    for text, doc in zip(texts, nlp.pipe(texts), strict=True):
        blocked = [(m.start(), m.end()) for m in _MARKER_RE.finditer(text)]
        for start, end in _groups(doc, blocked):
            term = text[start:end].strip()
            if _excluded(term, sanitiser):
                continue
            counts[term] = counts.get(term, 0) + 1
            examples.setdefault(term, _example(text, start, end))
    ordered = sorted(counts, key=lambda t: (-counts[t], t.lower()))
    return [Candidate(t, counts[t], examples[t]) for t in ordered]


def parse_selection(answer: str, n: int) -> list[int]:
    """Parse `all` / `none` / `1,3,7-12` into sorted 0-based indices.
    Raises ValueError on anything else, or a number outside 1..n."""
    a = answer.strip().lower()
    if a in _SELECT_ALL:
        return list(range(n))
    if a in _SELECT_NONE:
        return []
    picked: set[int] = set()
    for part in re.split(r"[,\s]+", a):
        if not part:
            continue
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
        if not m:
            raise ValueError(f"not a number or range: {part!r}")
        lo = int(m.group(1))
        hi = int(m.group(2) or lo)
        if lo > hi:
            lo, hi = hi, lo
        if lo < 1 or hi > n:
            raise ValueError(f"{part} is outside 1–{n}")
        picked.update(range(lo - 1, hi))
    return sorted(picked)


def _ask(ask: Callable[[str], str], prompt: str) -> str | None:
    try:
        return ask(prompt)
    except EOFError:
        return None


def prompt_selection(
    candidates: list[Candidate],
    ask: Callable[[str], str] = input,
    out: Callable[[str], None] = print,
) -> list[Candidate]:
    """Show the numbered list and ask which to redact. Re-asks on invalid input;
    end of input counts as 'none'."""
    if not candidates:
        out("  No proper nouns left to review.")
        return []
    width = len(str(len(candidates)))
    out(f"  {len(candidates)} proper noun(s) left in the sanitised text:")
    for i, c in enumerate(candidates, start=1):
        out(f"   {i:>{width}}. {c.term}  ({c.count}×)   {c.example}")
    while True:
        answer = _ask(ask, "  Redact which? [all / none / e.g. 1,3,7-12] (Enter = none): ")
        if answer is None:
            return []
        try:
            return [candidates[i] for i in parse_selection(answer, len(candidates))]
        except ValueError as exc:
            out(f"  ⚠️  {exc}")


def prompt_save(
    terms: list[str],
    default_path: Path,
    ask: Callable[[str], str] = input,
    out: Callable[[str], None] = print,
) -> Path | None:
    """Offer to save picked terms as a blacklist file (merging into an existing
    one). Returns the path written, or None."""
    if not terms:
        return None
    answer = _ask(ask, f"  Save these {len(terms)} term(s) as a blacklist file? [y/N]: ")
    if not answer or answer.strip().lower() not in {"y", "yes", "j", "ja"}:
        return None
    while True:
        raw = _ask(ask, f"  File [{default_path}]: ")
        if raw is None:
            return None
        path = Path(raw.strip().strip("\"'")) if raw.strip() else default_path
        try:
            if path.exists():
                load_blocklist_file(path)  # refuse to append to a malformed file
            added = save_blocklist_file(
                path,
                [{"term": t, "type": DEFAULT_TYPE} for t in terms],
                header="Terms picked in doc-sanitiser's proper-noun review.",
            )
        except (BlocklistFileError, OSError) as exc:
            out(f"  ⚠️  {exc}")
            continue
        out(f"  ✓ Saved {added} new term(s) to {path}")
        return path
