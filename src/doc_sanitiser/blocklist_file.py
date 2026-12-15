"""blocklist_file — a plain-text list of extra terms to redact.

A blacklist file is a `.md` or `.txt` file with one term per line, for people
who should not have to edit YAML:

    # Klant: Zeemeeuw            ← a line starting with # is a comment/heading
    - Acme Water                 ← bullets (-, *, +, 1.) are optional
    Jan Jansen | NAME            ← optional "| TYPE" sets the marker label
    Project Zeemeeuw | project   ← lower-case types are upper-cased

A plain line becomes `[REDACTED:CUSTOM]`. The entries are merged into the rules'
blocklist, so they get the same whole-word matching and whole-filename redaction
as terms in the YAML.
"""

from __future__ import annotations

import re
from pathlib import Path

DEFAULT_TYPE = "CUSTOM"
SUFFIXES = (".md", ".txt")

_TYPE_RE = re.compile(r"^[A-Z][A-Z0-9_-]*$")
_BULLET_RE = re.compile(r"^(?:[-*+]\s+|\d+[.)]\s+)")
# The Presidio pass drops every candidate of 2 characters or fewer (initials,
# single letters), so a shorter blocklist term could never be redacted.
MIN_TERM_LENGTH = 3


class BlocklistFileError(ValueError):
    """A blacklist file that cannot be used, with the file and line in the message."""


def parse_blocklist_text(text: str, source: str = "<text>") -> list[dict]:
    """Parse blacklist-file text into `[{"term": …, "type": …}]`, deduplicated
    on the term (first occurrence wins). Raises BlocklistFileError on a line that
    cannot be used, naming `source` and the line number."""
    entries: list[dict] = []
    seen: set[str] = set()
    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith(("#", "<!--")):
            continue
        line = _BULLET_RE.sub("", line, count=1).strip()

        rtype = DEFAULT_TYPE
        if "|" in line:
            line, _, type_part = line.rpartition("|")
            line, rtype = line.strip(), type_part.strip().upper()
            if not _TYPE_RE.match(rtype):
                raise BlocklistFileError(
                    f"{source}:{lineno}: label {type_part.strip()!r} is not usable. "
                    "Use letters, digits, '-' or '_', starting with a letter "
                    "(e.g. NAME, ORG, PROJECT)."
                )

        term = _strip_quotes(line)
        if not term:
            raise BlocklistFileError(f"{source}:{lineno}: no term before the '|'.")
        if len(term) < MIN_TERM_LENGTH:
            raise BlocklistFileError(
                f"{source}:{lineno}: {term!r} is too short — terms of "
                f"{MIN_TERM_LENGTH - 1} characters or fewer are never redacted."
            )
        if term in seen:
            continue
        seen.add(term)
        entries.append({"term": term, "type": rtype})
    return entries


def load_blocklist_file(path: str | Path) -> list[dict]:
    """Read a `.md`/`.txt` blacklist file. Raises BlocklistFileError when the file
    is missing, has another extension, or contains an unusable line."""
    path = Path(path)
    if path.suffix.lower() not in SUFFIXES:
        raise BlocklistFileError(
            f"{path}: a blacklist file must be .md or .txt (got '{path.suffix or 'none'}')."
        )
    if not path.is_file():
        raise BlocklistFileError(f"{path}: file not found.")
    # utf-8-sig: Notepad on Windows writes a byte-order mark.
    text = path.read_text(encoding="utf-8-sig")
    return parse_blocklist_text(text, source=str(path))


def load_blocklist_files(paths) -> list[dict]:
    """Load several files into one deduplicated list (first occurrence wins)."""
    merged: list[dict] = []
    seen: set[str] = set()
    for p in paths or ():
        for entry in load_blocklist_file(p):
            if entry["term"] not in seen:
                seen.add(entry["term"])
                merged.append(entry)
    return merged


def format_blocklist(entries, header: str | None = None) -> str:
    """Render entries in the file format `parse_blocklist_text` reads back."""
    lines: list[str] = []
    if header:
        lines += [f"# {h}" if h else "#" for h in header.splitlines()]
        lines.append("")
    for e in entries:
        rtype = e.get("type") or DEFAULT_TYPE
        lines.append(f"- {e['term']}" if rtype == DEFAULT_TYPE else f"- {e['term']} | {rtype}")
    return "\n".join(lines) + "\n"


def save_blocklist_file(path: str | Path, entries, header: str | None = None) -> int:
    """Write `entries` to `path`. An existing file is MERGED, not overwritten:
    its terms are kept and only new ones are appended. Returns the number of
    terms added."""
    path = Path(path)
    if path.suffix.lower() not in SUFFIXES:
        raise BlocklistFileError(
            f"{path}: save the blacklist as .md or .txt so it can be read back."
        )
    if path.exists():
        existing = load_blocklist_file(path)
        known = {e["term"] for e in existing}
        new = [e for e in entries if e["term"] not in known]
        if new:
            current = path.read_text(encoding="utf-8-sig")
            with path.open("a", encoding="utf-8") as f:
                if current and not current.endswith("\n"):
                    f.write("\n")
                f.write(format_blocklist(new))
        return len(new)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(format_blocklist(entries, header), encoding="utf-8")
    return len(entries)


def _strip_quotes(s: str) -> str:
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'`":
        s = s[1:-1].strip()
    return s
