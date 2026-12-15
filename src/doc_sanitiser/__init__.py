"""doc_sanitiser — offline redaction of Dutch Word/PowerPoint documents.

Rules (regex) + Microsoft Presidio with spaCy nl_core_news_lg. Nothing leaves
the machine. See README.md.

    from doc_sanitiser import build_sanitiser, sanitise_text
    san = build_sanitiser("my_rules.yaml")          # build ONCE (loads spaCy)
    text, log = sanitise_text("Bel Jan op 06-12345678", san)
"""

from doc_sanitiser.engine import (
    DEFAULT_RULES,
    SPACY_MODEL,
    Sanitiser,
    apply_presidio_to_text,
    apply_rules_to_text,
    build_report,
    build_sanitiser,
    compile_rules,
    iter_docx_paragraphs,
    iter_pptx_paragraphs,
    load_rules,
    main,
    process_doc,
    process_pptx,
    sanitise_blocks,
    sanitise_text,
)

__version__ = "0.1.0"

__all__ = [
    "DEFAULT_RULES",
    "SPACY_MODEL",
    "Sanitiser",
    "apply_presidio_to_text",
    "apply_rules_to_text",
    "build_report",
    "build_sanitiser",
    "compile_rules",
    "iter_docx_paragraphs",
    "iter_pptx_paragraphs",
    "load_rules",
    "main",
    "process_doc",
    "process_pptx",
    "sanitise_blocks",
    "sanitise_text",
]
