"""Tests for template rendering, Windows path sanitization, collision handling, and safe filing."""

from __future__ import annotations

from pathlib import Path

import pytest

from docscan.config import AppConfig
from docscan.filing import (
    is_valid_iso_date,
    render_destination_path,
    resolve_collision,
    safe_file_document,
    sanitize_segment,
    should_auto_file,
)
from docscan.llm import ExtractedMetadata


def test_sanitize_segment_windows_safety() -> None:
    assert sanitize_segment('Allianz: Versicherungs/AG * "Test"') == "Allianz-Versicherungs-AG-Test"
    assert sanitize_segment("CON") == "_CON"
    assert sanitize_segment("prn.txt") == "_prn.txt"
    assert sanitize_segment("   ...   ") == "Unknown"
    assert sanitize_segment("Ärztliche Bescheinigung") == "Ärztliche-Bescheinigung"


def test_is_valid_iso_date() -> None:
    assert is_valid_iso_date("2026-11-25") is True
    assert is_valid_iso_date("2025-02-29") is False
    assert is_valid_iso_date("25.11.2026") is False
    assert is_valid_iso_date("") is False


def test_render_destination_path_default_template(tmp_path: Path) -> None:
    cfg = AppConfig(output_dir=str(tmp_path / "filed"))
    dest = render_destination_path(
        cfg,
        {
            "doc_date": "2026-03-14",
            "sender": "Allianz Versicherung",
            "subject": "KFZ Rechnung 2026",
            "category": "Insurance",
        },
        base_dir=tmp_path,
    )
    assert dest == (tmp_path / "filed" / "Insurance" / "2026" / "2026-03-14_Allianz-Versicherung_KFZ-Rechnung-2026.pdf").resolve()


def test_render_destination_prevents_path_traversal(tmp_path: Path) -> None:
    cfg = AppConfig(output_dir=str(tmp_path / "filed"))
    dest = render_destination_path(
        cfg,
        {
            "doc_date": "2026-03-14",
            "sender": "..\\..\\evil",
            "subject": "../secret",
            "category": "../../Windows",
        },
        base_dir=tmp_path,
    )
    assert dest.is_relative_to((tmp_path / "filed").resolve())


def test_resolve_collision_appends_counter(tmp_path: Path) -> None:
    first = tmp_path / "2026-01-01_Telekom_Rechnung.pdf"
    first.write_bytes(b"%PDF-1.4\n1")
    second = resolve_collision(first)
    assert second.name == "2026-01-01_Telekom_Rechnung_2.pdf"
    second.write_bytes(b"%PDF-1.4\n2")
    third = resolve_collision(first)
    assert third.name == "2026-01-01_Telekom_Rechnung_3.pdf"


def test_safe_file_document_deletes_original_only_after_write(tmp_path: Path) -> None:
    watch = tmp_path / "inbox"
    watch.mkdir()
    orig = watch / "scan001.pdf"
    orig.write_bytes(b"%PDF-1.4 original")

    searchable = tmp_path / "searchable.pdf"
    searchable.write_bytes(b"%PDF-1.4 searchable content")

    dest = tmp_path / "filed" / "Invoices" / "2026" / "2026-05-01_Telekom_Rechnung.pdf"
    final = safe_file_document(searchable, dest, source_path=orig, delete_original=True)

    assert final.is_file()
    assert final.read_bytes() == b"%PDF-1.4 searchable content"
    assert not orig.exists()


def test_safe_file_document_preserves_original_on_missing_searchable(tmp_path: Path) -> None:
    orig = tmp_path / "scan002.pdf"
    orig.write_bytes(b"%PDF-1.4 original")

    with pytest.raises(FileNotFoundError):
        safe_file_document(tmp_path / "missing.pdf", tmp_path / "filed" / "out.pdf", source_path=orig, delete_original=True)

    assert orig.is_file()


def test_should_auto_file_rules() -> None:
    cfg = AppConfig(confidence_threshold=0.80)
    good = ExtractedMetadata(
        date="2026-04-12",
        sender="Telekom",
        document_type="Rechnung",
        subject="Internet April 2026",
        category="Invoices",
        language="de",
        summary="Monatsrechnung über 44,95 EUR.",
        confidence=0.92,
        reasoning="Clear header and date.",
    )
    ok, reasons = should_auto_file(good, cfg, "Telekom Deutschland Rechnung 12.04.2026 Betrag 44,95 EUR")
    assert ok is True
    assert reasons == []

    low_conf = good.model_copy(update={"confidence": 0.65})
    ok2, reasons2 = should_auto_file(low_conf, cfg, "Telekom Deutschland Rechnung 12.04.2026 Betrag 44,95 EUR")
    assert ok2 is False
    assert any("below threshold" in r for r in reasons2)

    missing_date = good.model_copy(update={"date": ""})
    ok3, reasons3 = should_auto_file(missing_date, cfg, "Telekom Deutschland Rechnung Betrag 44,95 EUR")
    assert ok3 is False
    assert any("date" in r.lower() for r in reasons3)
