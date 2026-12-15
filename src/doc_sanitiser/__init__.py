"""doc_sanitiser — offline redaction of Dutch Word/PowerPoint documents.

Rules (regex) + Microsoft Presidio with spaCy nl_core_news_lg. Nothing leaves
the machine. See README.md.

    from doc_sanitiser import build_sanitiser, sanitise_text
    san = build_sanitiser("my_rules.yaml")          # build ONCE (loads spaCy)
    text, log = sanitise_text("Bel Jan op 06-12345678", san)
"""

from doc_sanitiser.blocklist_file import (
    BlocklistFileError,
    load_blocklist_file,
    load_blocklist_files,
    parse_blocklist_text,
    save_blocklist_file,
)
from doc_sanitiser.engine import (
    DEFAULT_RULES,
    REVIEW_RECOGNIZER,
    SPACY_MODEL,
    Sanitiser,
    apply_presidio_to_text,
    apply_rules_to_text,
    build_report,
    build_sanitiser,
    compile_rules,
    document_texts,
    extend_blocklist,
    iter_docx_paragraphs,
    iter_pptx_paragraphs,
    load_rules,
    main,
    process_doc,
    process_pptx,
    sanitise_blocks,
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

__version__ = "0.2.0"

__all__ = [
    "DEFAULT_RULES",
    "REVIEW_RECOGNIZER",
    "SPACY_MODEL",
    "BlocklistFileError",
    "Candidate",
    "ReviewUnavailable",
    "Sanitiser",
    "apply_presidio_to_text",
    "apply_rules_to_text",
    "build_report",
    "build_sanitiser",
    "compile_rules",
    "document_texts",
    "extend_blocklist",
    "find_candidates",
    "iter_docx_paragraphs",
    "iter_pptx_paragraphs",
    "load_blocklist_file",
    "load_blocklist_files",
    "load_rules",
    "main",
    "parse_blocklist_text",
    "parse_selection",
    "process_doc",
    "process_pptx",
    "prompt_save",
    "prompt_selection",
    "sanitise_blocks",
    "sanitise_text",
    "save_blocklist_file",
]
