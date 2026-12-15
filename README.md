# doc_sanitiser

Makes a **redacted copy** of a Word (`.docx`) or PowerPoint (`.pptx`) file. Names, addresses,
phone numbers, BSNs, bank accounts and other sensitive details are replaced by markers such as
`[REDACTED:NAME]`. Your original file is never changed.

- **Runs entirely on your own computer.** Nothing is uploaded; the language model is local.
- **Built for Dutch documents** (it uses the Dutch spaCy model `nl_core_news_lg`).
- **Layout is kept**: styles, tables, slides and speaker notes stay where they were.

> **Always check the result before you share it.** The sanitiser is very good, but not perfect:
> it can miss an unusual name, and it can redact a harmless word. It does **not** look inside
> images, screenshots, charts or SmartArt, and it does not read slide comments.

---

## Quick start

You need **uv**, a small tool that installs Python and everything this project needs.

**1. Install uv (once).**

| macOS / Linux | Windows (PowerShell) |
| --- | --- |
| `curl -LsSf https://astral.sh/uv/install.sh \| sh` | `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 \| iex"` |
| or `brew install uv` | or `winget install --id=astral-sh.uv -e` |

Close and reopen the terminal afterwards so the `uv` command is found.

**2. Get the project.** Click **Use this template** on GitHub (gives you your own copy), or
download / clone it. Then open a terminal *in the project folder*.

**3. Install (once).** The first run downloads the Dutch language model (~560 MB), so it is slow.

```bash
uv sync
```

**4. Sanitise a file.**

macOS / Linux:

```bash
uv run doc-sanitiser ~/Documents/verslag.docx
```

Windows (PowerShell — write the path out in full; `~` does not work there):

```powershell
uv run doc-sanitiser "C:\Users\YourName\Documents\verslag.docx"
```

The redacted copy appears in an `output` folder inside the project: `verslag_sanitised.docx`
(or `.pptx`). Add `--output-dir <folder>` to put it elsewhere, and `--report` to also get a list
of everything that was redacted.

What you see — the two questions are optional, press **Enter** to skip them (see
[Two optional extras](#two-optional-extras)):

```text
── Document sanitiser ──
  Input  : verslag.docx
  Blacklist file (.md/.txt) — path, or Enter to skip:
  After sanitising, review the proper nouns that are left? [y/N]:
  Rules  : default_rules.yaml  (5 regex · 0 blocklist · 30 allow-list terms)
  Engine : Presidio + nl_core_news_lg  (score≥0.40, loaded in 2.1s)

  ✓ Pass 1 — rules          4 redactions  (EMAIL: 1 · PHONE: 2 · POSTAL_CODE: 1)
  ✓ Pass 2 — Presidio      31 redactions  (LOC: 3 · NAME: 12 · ORG: 16)

  ✓ Output: output/verslag_sanitised.docx  (88.1 KB, 0.6s)
```

> **Windows:** these instructions have **not been tested on a Windows machine**. They use only
> cross-platform tools (uv, Python), but if something does not work, please open an issue.

---

## Two optional extras

### Your own list of words to hide (a blacklist file)

Some names should *always* go, even when the model doesn't recognise them: a client, a project
name, a small supplier. Write them in a plain text file, `.md` or `.txt`, one per line:

```markdown
# Words to hide in the Zeemeeuw documents
- Zeemeeuw
- Acme Water
- Jan de Vries | NAME
- Project Albatros | PROJECT
```

- A line starting with `#` is a comment. Bullets (`-`, `*`, `1.`) are optional.
- A plain line becomes `[REDACTED:CUSTOM]`. Add `| LABEL` to choose the label, e.g. `| NAME` →
  `[REDACTED:NAME]`.
- Each term is matched as a whole word, upper or lower case. A term of 2 characters or fewer is
  refused, because it would never be redacted.

Give the file's path when asked, or pass it directly (repeat `--blocklist` for several files):

```bash
uv run doc-sanitiser ~/Documents/verslag.docx --blocklist ~/Documents/zeemeeuw.md
```

```powershell
uv run doc-sanitiser "C:\Users\YourName\Documents\verslag.docx" --blocklist "C:\Users\YourName\Documents\zeemeeuw.md"
```

Tip: you can drag the file into the terminal window instead of typing its path.

### Pick the names that are left (proper-noun review)

After sanitising, the tool can list every word that **looks like a name** and is still in the
document: a capitalised word in the middle of a sentence, or a word the language model sees as a
name. You choose which ones should go:

```text
  4 proper noun(s) left in the sanitised text:
   1. Rijkswaterstaat  (3×)   …het overleg met Rijkswaterstaat over de dijk…
   2. Belastingdienst  (1×)   De brief van de Belastingdienst kwam…
   3. Teams  (1×)   …overleggen via Teams aan…
   4. De Vries  (1×)   Neem contact op met De Vries over…
  Redact which? [all / none / e.g. 1,3,7-12] (Enter = none): 1,2,4
```

The document is then sanitised again with your picks added (as `[REDACTED:CUSTOM]`), and you are
offered to **save them as a blacklist file**. Pass that file with `--blocklist` next time and the
same words go without asking.

Answer `all`, `none` (or Enter), single numbers, or ranges like `7-12`. To turn the review on
without the question, add `--review-proper-nouns`. It needs the language model, so it does not
work together with `--no-presidio`.

The list is a helper, not a guarantee: it also shows ordinary capitalised words (slide labels in
ALL CAPS, for example), and it cannot spot a name written in lower case.

### In scripts

The questions are only asked when you run the tool yourself in a terminal. When the input comes
from a script or a pipe, nothing is asked. Add `--no-input` to be sure. With `--no-input`,
`--review-proper-nouns` only prints the list.

---

## What gets redacted

| Marker | What | Example |
| --- | --- | --- |
| `[REDACTED:NAME]` | People, including "Surname, Firstname" forms | `Jan Bakker`, `Ginkel van, Nick` |
| `[REDACTED:LOC]` | Places | `Utrecht` |
| `[REDACTED:ORG]` | Organisations the model recognises — **many are missed**, see limitations | `Rabobank` |
| `[REDACTED:EMAIL]` | E-mail addresses | `jan@example.org` |
| `[REDACTED:PHONE]` | Dutch phone numbers | `06-12345678`, `+31 30 1234567` |
| `[REDACTED:IBAN]` | Bank accounts | `NL91ABNA0417164300` |
| `[REDACTED:POSTAL_CODE]` | Dutch postcodes | `3542 AD` |
| `[REDACTED:BSN]` | Citizen service numbers — only **real** ones (they must pass the *elfproef*, the checksum every BSN satisfies) | `111222333` |
| `[REDACTED:IP]` | IP addresses | `192.168.10.25` |
| `[REDACTED:URL]` | Web addresses | `https://example.org/pagina` |
| `[REDACTED:FILE]` | A file name containing one of *your* blocklisted terms (see below) | `Acme_offerte.pdf` |
| your own | Anything you list in your own rules | `[REDACTED:CUSTOMER]` |

**Deliberately kept:** Jira / TestRail / Confluence and their issue keys (`ABC-950`): naming them
leaks nothing, and removing them breaks the link back to the source. Common Dutch document words
that the model tends to mistake for names (`Proces`, `Distributielijst`, `Postcode`, …).

**Where it looks:** in Word — body text, tables, headers and footers, and the document
properties (author, title, …; the author is always fully redacted). In PowerPoint — every slide
(also text inside grouped shapes and tables), speaker notes, slide masters and layouts, and the
document properties.

**Headings and slide titles** are treated more carefully: only your blocklist, BSNs and your own
patterns apply there. The model's guesses do not, because it often mistakes short capitalised
titles for names.

---

## Reading the report

With `--report` you also get `<name>_cleaner_report.json`: a count per type, plus one line per
redaction with the original text and where it was found (`slide3:notes`, a paragraph number,
`core:author`), the pass that found it (`rule`, `presidio`, or `review` for your picks) and the
recognizer that matched (`SpacyRecognizer` for the model, `blocklist_ORG` for a blocklist term,
and so on). Use it to check what was removed. **The report contains the original sensitive
text — treat it as confidential and don't share it with the sanitised document.**

---

## Making it fit your organisation

The built-in rules know nothing about *your* organisation. Make your own rules file:

1. Copy `src/doc_sanitiser/rules/default_rules.yaml` to a file **outside this repository**, or to
   `my_rules.yaml` in the project folder (that name is already excluded from git).
2. Add what you need (examples below).
3. Run with `--rules`:

   ```bash
   uv run doc-sanitiser verslag.docx --rules my_rules.yaml
   ```

> If you made this repository from the template and it is **public**, never commit a rules file
> with real names in it: the blocklist itself is sensitive.

```yaml
blocklist:                       # always redact these exact terms
  - term: "Acme Water"
    type: ORG                    # → [REDACTED:ORG]
  - term: "Project Zeemeeuw"
    type: PROJECT                # any label you like → [REDACTED:PROJECT]

allow_list:                      # never redact these
  - "Werkinstructie"

custom_recognizers:              # your own number formats
  - name: customer_number
    type: REF
    regex: '\bAC-\d{6}\b'        # AC-123456 → [REDACTED:REF]
    score: 0.9
```

A blocklisted term is matched as a whole word, and when it appears inside a file name
(`Acme_Water_offerte.pdf`) the **whole file name** is redacted, since the rest of the name
would still give it away.

**Too much redacted?** Add the word to `allow_list`. **Something missed?** Add it to `blocklist`,
or put it in a [blacklist file](#your-own-list-of-words-to-hide-a-blacklist-file) if you don't
want to edit YAML. A term in a blacklist file wins over the same term in `allow_list`.

---

## Known limitations

- **Images are not scanned.** Text inside pictures, screenshots and scanned pages stays visible.
- **Charts, SmartArt, slide comments and embedded objects** are not read.
- **Formatting inside a changed line.** When a paragraph gets a redaction, it takes the
  formatting of its first part: a bold word or a link *later in that same line* loses its
  formatting (in PowerPoint a slide-number field in that line becomes plain text). Lines without
  a redaction are untouched.
- **Organisations are often missed.** The model knows some (`Rabobank`) but misses many others,
  for example `Rijkswaterstaat`, `Belastingdienst` and `Heijmans NV`. Put every organisation that
  matters to you in your `blocklist` or a blacklist file. The proper-noun review helps you find
  them.
- **With `--no-presidio`, blocklist terms are only applied inside file names**, not in the text:
  the blocklist is matched by the Presidio pass. The tool warns you when this happens.
- **The model makes mistakes.** It sometimes redacts an ordinary word (often a capitalised word at
  the start of a sentence, or ALL-CAPS labels on slides) and can miss an unusual name. Tune with
  `allow_list` / `blocklist`.
- **A web address at the end of a sentence takes the full stop with it.** For example,
  `zie https://example.org.` becomes `zie [REDACTED:URL]`.

---

## For developers

### How it works

Two passes over every paragraph, both offline:

1. **Rules** — the regexes in `regex_patterns`, applied **in file order** (that order matters:
   IBAN must come before PHONE, or a bank account is redacted as a phone number). Also redacts whole
   file names that contain a blocklisted term.
2. **Presidio** — Microsoft Presidio with spaCy `nl_core_news_lg`, plus our own recognizers:
   BSN with elfproef validation, every `custom_recognizers` entry, and one recognizer per
   blocklist type. Our own recognizers score 1.0 (blocklist) so they beat the model's 0.85, and
   they are never undone by `allow_patterns`.

Then, per candidate span:

- **Surname expansion:** a detected given name is widened leftwards over a Dutch/EU surname block
  (`Ginkel van, Nick`, `Leyen, von der, Ursula`), unless the "surname" is allow-listed.
- **Filtering:** spans below `presidio.score_threshold` are dropped, and so are spans of 2
  characters or fewer, URLs without `://` or `www.`, allow-pattern matches (except from our own
  recognizers), and anything overlapping an existing marker.
- **Overlap resolution:** the highest score wins, with longer spans winning ties. Substitution
  runs right to left.

Zero-width characters are stripped before both passes. A paragraph whose only change would be
that strip is left untouched.

### Python API

```python
from doc_sanitiser import build_sanitiser, sanitise_text, sanitise_blocks

san = build_sanitiser("my_rules.yaml")               # build ONCE — loads spaCy (~2 s)
text, log = sanitise_text("…", san, where="piece[3]")
text, log = sanitise_text("Hoofdstuk 2", san, deterministic_only=True)   # heading mode
blocks, log = sanitise_blocks(blocks, san)           # any dataclass with text/headers/rows
```

Blacklist files and the proper-noun review:

```python
from doc_sanitiser import (load_blocklist_file, build_sanitiser, extend_blocklist,
                           find_candidates, document_texts)

extra = load_blocklist_file("zeemeeuw.md")                  # [{"term": …, "type": …}]
san = build_sanitiser("my_rules.yaml", extra_blocklist=extra)
cands = find_candidates(document_texts(doc), san)          # Candidate(term, count, example)
san2 = extend_blocklist(san, [{"term": c.term, "type": "CUSTOM"} for c in cands[:3]])
```

`extend_blocklist` returns a new sanitiser and does not reload spaCy or change `san`. Its log
entries carry `recognizer == REVIEW_RECOGNIZER`.

`build_sanitiser(use_ner=False)` gives a rules-only sanitiser (no model needed).
`process_doc(Document)` / `process_pptx(Presentation)` sanitise an opened document in place;
`iter_docx_paragraphs` / `iter_pptx_paragraphs` walk the same paragraphs they do.

### Tests

```bash
uv run pytest -q          # tests use fictional rules in tests/fixtures/test_rules.yaml
uv run ruff check .
```

---

## History

doc_sanitiser was extracted from the `fo_doc_gen` project (v1.5.0), where it had been hardened
on real Dutch functional-design documents. Notable fixes carried over:

- `ORGANIZATION` was once missing from the entity map, so every organisation the model found was
  silently kept.
- Surname-first names (`Ginkel van, Nick`) leaked their surname until surname expansion was added.
- The blocklist now crosses underscores (`Acme_Globex.pdf`). Presidio's own deny-list does not,
  which redacted the same name in one place and not in another.
- Headings used to skip the Presidio pass entirely, which exempted them from the blocklist.
- PHONE used to sit above IBAN in the rules, which redacted bank accounts as phone numbers.

The extraction was verified against the original: a fixed corpus (34 texts, a generated `.docx`
and `.pptx`) and two real documents produced **byte-identical** output and audit logs.

## License

GPL-3.0-or-later — see [LICENSE](LICENSE).
