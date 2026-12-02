"""Integration tests for the DocScan pipeline (auto-file, review queue, safe original deletion)."""

from __future__ import annotations

import shutil
from pathlib import Path

from docscan.config import AppConfig
from docscan.database import Database
from docscan.llm import ExtractedMetadata
from docscan.ocr import OCRResult
from docscan.pipeline import DocScanPipeline


def _fake_ocr(src: Path, dst: Path, _cfg: AppConfig) -> OCRResult:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    return OCRResult(
        searchable_pdf_path=dst,
        text="Telekom Deutschland GmbH\nRechnung Nr. 12345\nDatum: 15.03.2026\nBetrag: 49,95 EUR",
        page_count=1,
        used_ocr=True,
    )


def test_pipeline_auto_files_high_confidence_and_deletes_original(tmp_path: Path) -> None:
    cfg = AppConfig(
        watch_dir=str(tmp_path / "inbox"),
        output_dir=str(tmp_path / "filed"),
        data_dir=str(tmp_path / ".docscan"),
        confidence_threshold=0.80,
        delete_original_after_filing=True,
    )
    db = Database(tmp_path / ".docscan" / "docscan.db")

    def fake_llm(_text: str, _name: str, _c: AppConfig):
        meta = ExtractedMetadata(
            date="2026-03-15",
            sender="Telekom",
            document_type="Rechnung",
            subject="Festnetz Rechnung März",
            category="Invoices",
            language="de",
            summary="Telekom Rechnung über 49,95 EUR.",
            confidence=0.95,
            reasoning="Clear invoice date and sender.",
        )
        return meta, meta.model_dump_json()

    pipeline = DocScanPipeline(cfg, db, base_dir=tmp_path, ocr_runner=_fake_ocr, llm_extractor=fake_llm)
    inbox_pdf = tmp_path / "inbox" / "scan_telekom.pdf"
    inbox_pdf.write_bytes(b"%PDF-1.4 fake scanned pdf")

    queued = pipeline.enqueue_watch_file(inbox_pdf)
    assert queued is not None
    result = pipeline.process_document(queued["id"])

    assert result is not None
    assert result["status"] == "filed"
    filed = Path(result["filed_path"])
    assert filed.is_file()
    assert filed.name == "2026-03-15_Telekom_Festnetz-Rechnung-März.pdf"
    assert filed.parent.name == "2026"
    assert filed.parent.parent.name == "Invoices"
    assert not inbox_pdf.exists()
    db.close()


def test_pipeline_holds_low_confidence_in_review_and_files_on_approval(tmp_path: Path) -> None:
    cfg = AppConfig(
        watch_dir=str(tmp_path / "inbox"),
        output_dir=str(tmp_path / "filed"),
        data_dir=str(tmp_path / ".docscan"),
        confidence_threshold=0.85,
        delete_original_after_filing=True,
    )
    db = Database(tmp_path / ".docscan" / "docscan.db")

    def low_conf_llm(_text: str, _name: str, _c: AppConfig):
        meta = ExtractedMetadata(
            date="2026-04-01",
            sender="Allianz",
            document_type="Brief",
            subject="Versicherungsnachtrag",
            category="Insurance",
            language="de",
            summary="Nachtrag zur Police.",
            confidence=0.60,
            reasoning="Date slightly blurry.",
        )
        return meta, meta.model_dump_json()

    pipeline = DocScanPipeline(cfg, db, base_dir=tmp_path, ocr_runner=_fake_ocr, llm_extractor=low_conf_llm)
    inbox_pdf = tmp_path / "inbox" / "scan_blurry.pdf"
    inbox_pdf.write_bytes(b"%PDF-1.4 blurry scan")

    queued = pipeline.enqueue_watch_file(inbox_pdf)
    assert queued is not None
    result = pipeline.process_document(queued["id"])

    assert result is not None
    assert result["status"] == "needs_review"
    # Original MUST still remain untouched in inbox while awaiting review
    assert inbox_pdf.is_file()

    # Duplicate scan while waiting in review should not re-queue
    assert pipeline.enqueue_watch_file(inbox_pdf) is None

    # User edits and approves
    filed_doc = pipeline.approve_and_file(
        queued["id"],
        {
            "doc_date": "2026-04-02",
            "sender": "Allianz",
            "subject": "KFZ Nachtrag 2026",
            "category": "Insurance",
        },
    )
    assert filed_doc["status"] == "filed"
    assert Path(filed_doc["filed_path"]).is_file()
    assert not inbox_pdf.exists()
    db.close()
