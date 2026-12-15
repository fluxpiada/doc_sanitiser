"""
test_sanitiser.py — smoke test for doc_sanitiser.

Builds a tiny .docx containing one of each redaction pattern, runs the
sanitiser, and asserts every expected redaction appears in the output.
Also verifies structural integrity (paragraph / table / section counts)
and that the audit report is well-formed.

Run standalone:
    python tests/test_sanitiser.py

Or via pytest:
    pytest tests/test_sanitiser.py -v
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

from docx import Document

RULES = Path(__file__).resolve().parent / "fixtures" / "test_rules.yaml"

SAMPLE_PARAGRAPHS = [
    # BSN 111222333 satisfies the elfproef (66 % 11 == 0); the new Presidio
    # recognizer rejects invalid 9-digit strings, so the fixture has to use a
    # checksum-valid example.
    "Contact: Jan Bakker, j.bakker@acme.nl, 06-12345678. BSN: 111222333.",
    "Adres: Reactorweg 47, 3542 AD Utrecht.",
    "Het systeem koppelt aan SAP C4/HANA Service Cloud via SAP CPI.",
    "Klantvraag ingediend door Maria de Vries (Pakketpost data portal).",
    "Referentie: WRICEF 1234.",
]

# Tokens that MUST appear as [REDACTED:...] markers in the output.
# Type per token is the expected category; presence is what we assert,
# not exact count (rule ordering can split things).
EXPECTED_REDACTIONS = {
    "BSN",
    "EMAIL",
    "PHONE",
    "POSTAL_CODE",
    # SAP modules moved from the generic SYSTEM type to SAP-SUBSYSTEM: the
    # marker names the vendor while hiding the module, so the sanitised FO
    # stays readable. Plain SYSTEM remains available for non-SAP systems.
    "SAP-SUBSYSTEM",
    "VENDOR-INFRA",
    "REF",  # rule pass
    "NAME",
    "LOC",  # NER pass (Jan Bakker, Maria de Vries, Utrecht)
}


def _build_sample(path: Path) -> None:
    doc = Document()
    doc.add_heading("Test FO — Smoke", level=1)
    for para in SAMPLE_PARAGRAPHS:
        doc.add_paragraph(para)
    # MS Word field values that should also be redacted
    doc.core_properties.author = "Piet Jansen"
    doc.core_properties.last_modified_by = "Karin de Boer"
    doc.core_properties.title = "FO — Concept by Jan Bakker"
    doc.save(path)


def _run_sanitiser(input_docx: Path, output_dir: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "doc_sanitiser",
            str(input_docx),
            "--rules",
            str(RULES),
            "--output-dir",
            str(output_dir),
            "--report",
        ],
        capture_output=True,
        text=True,
        check=True,
    )


def test_sanitiser_smoke() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        sample = tmp / "test.docx"
        _build_sample(sample)

        result = _run_sanitiser(sample, tmp)
        assert "Pass 1 — rules" in result.stdout, result.stdout
        assert "Pass 2 — Presidio" in result.stdout, result.stdout

        # Sanitised DOCX exists and is structurally identical
        sanitised = tmp / "test_sanitised.docx"
        assert sanitised.exists(), "sanitised .docx missing"

        original_doc = Document(sample)
        sanitised_doc = Document(sanitised)
        assert len(original_doc.paragraphs) == len(sanitised_doc.paragraphs), (
            "paragraph count changed"
        )
        assert len(original_doc.tables) == len(sanitised_doc.tables), (
            "table count changed"
        )
        assert len(original_doc.sections) == len(sanitised_doc.sections), (
            "section count changed"
        )

        # Every expected redaction type must appear somewhere in the body
        body = "\n".join(p.text for p in sanitised_doc.paragraphs)
        missing = {t for t in EXPECTED_REDACTIONS if f"[REDACTED:{t}]" not in body}
        assert not missing, f"missing redactions: {missing}\n---\n{body}"

        # MS Word field values (core properties) must be sanitised too
        props = sanitised_doc.core_properties
        assert "Piet Jansen" not in (props.author or ""), (
            f"author leak: {props.author!r}"
        )
        assert "Karin de Boer" not in (props.last_modified_by or ""), (
            f"last_modified_by leak: {props.last_modified_by!r}"
        )
        assert "Jan Bakker" not in (props.title or ""), f"title leak: {props.title!r}"

        # Report is well-formed JSON with the expected top-level keys
        report_path = tmp / "test_cleaner_report.json"
        assert report_path.exists(), "report missing"
        report = json.loads(report_path.read_text(encoding="utf-8"))
        assert set(report) >= {"input", "output", "counts", "summary", "log"}, (
            report.keys()
        )
        assert report["summary"]["total"] == len(report["log"]), (
            "summary.total != len(log)"
        )

        print(
            f"  ✓ {len(report['log'])} redactions total "
            f"(rule={report['summary']['rule_based']}, "
            f"presidio={report['summary']['presidio_based']})"
        )
        print(f"  ✓ all expected types present: {sorted(EXPECTED_REDACTIONS)}")


if __name__ == "__main__":
    test_sanitiser_smoke()
    print("\n  ✓ test_sanitiser_smoke PASSED")
