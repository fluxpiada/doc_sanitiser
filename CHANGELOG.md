# Changelog

## v0.2.0 — blacklist file and proper-noun review (2026-12-15)

### Added

- **Blacklist file** (`--blocklist FILE`, repeatable; asked interactively when omitted): a
  `.md`/`.txt` file with one term per line. Lines can have bullets and `#` comments, and an
  optional `| LABEL` (default `CUSTOM`). Terms are merged into the rules' blocklist, so they get
  the same whole-word and whole-filename redaction, and they win over the allow-list. Unusable
  lines fail with file and line number. A UTF-8 BOM (Notepad) is accepted.
- **Proper-noun review** (`--review-proper-nouns`; asked interactively when omitted): lists the
  name-like terms that survived sanitising, with count and context. The user picks `all` / `none`
  / `1,3,7-12`. The document is re-sanitised from the original with the picks added (log
  `pass: "review"`), and the picks can be saved as a blacklist file, merged into an existing one.
- `--no-input`: never ask. Questions are only asked when stdin is a terminal.
- A warning when blacklist terms are combined with `--no-presidio`, where they only reach file
  names.
- API: `build_sanitiser(extra_blocklist=…)`, `extend_blocklist()` (adds terms without reloading
  spaCy, as ad-hoc recognizers, leaving the original sanitiser unchanged), `find_candidates()`,
  `document_texts()`, `parse_selection()`, `prompt_selection()`, `prompt_save()`,
  `load_blocklist_file(s)()`, `save_blocklist_file()`, `parse_blocklist_text()`.

### Fixed

- The report's `recognizer` field always held the entity type. Presidio's
  `recognition_metadata` is a dict and was read with `getattr`. It now names the recognizer:
  `SpacyRecognizer`, `PhoneRecognizer`, `nl_bsn_elfproef`, `blocklist_<TYPE>`, and
  `custom_<name>` for `custom_recognizers` entries. **Redactions are unchanged**: on the v0.1.0
  corpus every output text and log field except `recognizer` is identical.

---

## v0.1.0 — extracted from fo_doc_gen (2026-12-11)

First release as a standalone package. Behaviour is **identical** to the sanitiser in
fo_doc_gen v1.5.0. On a fixed corpus (34 texts plus a generated `.docx` and `.pptx`) and on two
real documents, the output and audit logs are byte-identical to the original module.

### Added

- Installable package `doc_sanitiser` with the `doc-sanitiser` command (`python -m doc_sanitiser`
  works too).
- **Packaged, company-neutral default rules** (`rules/default_rules.yaml`): email, IBAN (before
  phone), Dutch phone numbers and postcodes, IP addresses, an ALM allow-list and issue keys. No
  organisation-specific terms. Bring your own with `--rules`.
- **`custom_recognizers:`** in the rules YAML: your own number formats (e.g. a customer number) as
  pattern recognizers. Like the blocklist, they win over `allow_patterns`. A malformed entry is an
  error, not silently skipped.
- Public names `SPACY_MODEL`, `iter_docx_paragraphs` and `iter_pptx_paragraphs`. The old
  `_`-prefixed names remain as deprecated aliases for one version.
- A README for non-technical users, including Windows instructions (not tested on Windows).

### Changed

- The customer-number recognizer is no longer hardcoded. It moved to `custom_recognizers:` in the
  caller's rules file.

### Known

- Many organisations are not recognised by the model (`Rijkswaterstaat`, `Belastingdienst`), so
  blocklist the ones that matter.
- A URL at the end of a sentence swallows the full stop.

---
