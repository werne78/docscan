"""Tests for PDF text extraction via pypdfium2."""

from __future__ import annotations

from pathlib import Path

from fpdf import FPDF

from docscan.ocr import extract_pdf_text, extract_text_for_llm


def test_extract_pdf_text_reads_embedded_text_with_pypdfium2(tmp_path: Path) -> None:
    pdf_path = tmp_path / "sample.pdf"
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=14)
    pdf.cell(0, 10, text="Allianz Versicherungs-AG")
    pdf.ln()
    pdf.cell(0, 10, text="Rechnungsdatum: 02.12.2026 - Betrag: 199,50 EUR")
    pdf.output(str(pdf_path))

    text, pages = extract_pdf_text(pdf_path)
    assert pages == 1
    assert "Allianz Versicherungs-AG" in text
    assert "02.12.2026" in text
    assert "199,50 EUR" in text


def test_extract_text_for_llm_preserves_head_and_tail() -> None:
    long_text = ("HEADER " * 500) + ("MIDDLE " * 2000) + ("FOOTER " * 500)
    truncated = extract_text_for_llm(long_text, max_chars=2000)
    assert len(truncated) <= 2050
    assert truncated.startswith("HEADER")
    assert truncated.endswith("FOOTER")
    assert "middle truncated" in truncated
