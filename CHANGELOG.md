# Changelog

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
