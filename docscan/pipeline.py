"""End-to-end document processing pipeline with background worker queue."""

from __future__ import annotations

import hashlib
import logging
import queue
import shutil
import threading
from pathlib import Path
from typing import Any, Callable

from docscan.config import AppConfig, get_project_root, resolve_app_path
from docscan.database import Database, utc_now_iso
from docscan.filing import render_destination_path, safe_file_document, should_auto_file
from docscan.llm import ExtractedMetadata, LLMError, extract_metadata
from docscan.ocr import OCRError, OCRResult, extract_text_for_llm, run_ocr

logger = logging.getLogger("docscan.pipeline")

OCRRunner = Callable[[Path, Path, AppConfig], OCRResult]
LLMExtractor = Callable[[str, str, AppConfig], tuple[ExtractedMetadata, str]]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class DocScanPipeline:
    """Manages queuing, OCR, local LLM extraction, auto-filing, and review approvals."""

    def __init__(
        self,
        cfg: AppConfig,
        db: Database,
        *,
        base_dir: Path | None = None,
        ocr_runner: OCRRunner | None = None,
        llm_extractor: LLMExtractor | None = None,
    ) -> None:
        self.cfg = cfg
        self.db = db
        self.base_dir = base_dir or get_project_root()
        self.ocr_runner: OCRRunner = ocr_runner or run_ocr
        self.llm_extractor: LLMExtractor = llm_extractor or extract_metadata

        self._config_lock = threading.RLock()
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._stop_event = threading.Event()
        self._worker_thread: threading.Thread | None = None

        self.ensure_directories()

    @property
    def watch_dir(self) -> Path:
        with self._config_lock:
            return resolve_app_path(self.cfg.watch_dir, base_dir=self.base_dir)

    @property
    def output_dir(self) -> Path:
        with self._config_lock:
            return resolve_app_path(self.cfg.output_dir, base_dir=self.base_dir)

    @property
    def staging_dir(self) -> Path:
        with self._config_lock:
            return resolve_app_path(self.cfg.data_dir, base_dir=self.base_dir) / "staging"

    def ensure_directories(self) -> None:
        self.watch_dir.mkdir(parents=True, exist_ok=True)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.staging_dir.mkdir(parents=True, exist_ok=True)

    def update_config(self, new_cfg: AppConfig) -> None:
        with self._config_lock:
            self.cfg = new_cfg
        self.ensure_directories()

    def get_config(self) -> AppConfig:
        with self._config_lock:
            return self.cfg.model_copy(deep=True)

    def start(self) -> None:
        if self._worker_thread and self._worker_thread.is_alive():
            return
        self._stop_event.clear()
        # Re-queue unfinished jobs from a previous run
        for doc_id in self.db.get_unfinished_ids():
            self._queue.put(doc_id)
        self._worker_thread = threading.Thread(target=self._worker_loop, name="docscan-worker", daemon=True)
        self._worker_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._queue.put(None)
        if self._worker_thread and self._worker_thread.is_alive():
            self._worker_thread.join(timeout=5.0)

    def _worker_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                doc_id = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if doc_id is None:
                break
            try:
                self.process_document(doc_id)
            except Exception as exc:  # pragma: no cover - defensive catch
                logger.exception("Unhandled error processing document %s", doc_id)
                self.db.update_document(doc_id, status="failed", error_message=str(exc))
                self.db.add_event("error", f"Unhandled error: {exc}", document_id=doc_id)
            finally:
                self._queue.task_done()

    def enqueue_watch_file(self, file_path: Path) -> dict[str, Any] | None:
        """Stage a PDF discovered in the watch folder (leaving the original safely in place until filed)."""
        path = file_path.resolve()
        if not path.is_file() or path.suffix.lower() != ".pdf":
            return None
        if path.name.startswith("."):
            return None

        file_hash = sha256_file(path)
        if self.db.has_active_source(str(path), file_hash):
            return None

        doc = self.db.create_document(
            original_filename=path.name,
            file_hash=file_hash,
            source_path=str(path),
            status="queued",
        )
        doc_stage_dir = self.staging_dir / doc["id"]
        doc_stage_dir.mkdir(parents=True, exist_ok=True)
        staged_original = doc_stage_dir / "original.pdf"
        shutil.copy2(path, staged_original)

        doc = self.db.update_document(doc["id"], staged_original_path=str(staged_original))
        self.db.add_event("info", f"Queued from watch folder: {path.name}", document_id=doc["id"])
        self._queue.put(doc["id"])
        return doc

    def enqueue_uploaded_file(self, filename: str, content: bytes) -> dict[str, Any]:
        """Stage a PDF uploaded via the Web UI."""
        safe_name = Path(filename).name or "upload.pdf"
        if not safe_name.lower().endswith(".pdf"):
            safe_name += ".pdf"
        file_hash = hashlib.sha256(content).hexdigest()
        doc = self.db.create_document(
            original_filename=safe_name,
            file_hash=file_hash,
            source_path=None,
            status="queued",
        )
        doc_stage_dir = self.staging_dir / doc["id"]
        doc_stage_dir.mkdir(parents=True, exist_ok=True)
        staged_original = doc_stage_dir / "original.pdf"
        staged_original.write_bytes(content)

        doc = self.db.update_document(doc["id"], staged_original_path=str(staged_original))
        self.db.add_event("info", f"Queued via Web UI upload: {safe_name}", document_id=doc["id"])
        self._queue.put(doc["id"])
        return doc

    def scan_watch_folder(self) -> list[dict[str, Any]]:
        """Scan watch_dir and enqueue any PDFs not already active in the queue/review."""
        self.ensure_directories()
        queued: list[dict[str, Any]] = []
        for entry in sorted(self.watch_dir.iterdir()):
            if entry.is_file() and entry.suffix.lower() == ".pdf" and not entry.name.startswith("."):
                try:
                    doc = self.enqueue_watch_file(entry)
                    if doc:
                        queued.append(doc)
                except Exception as exc:
                    logger.warning("Could not enqueue %s: %s", entry, exc)
                    self.db.add_event("warning", f"Skipped {entry.name}: {exc}")
        return queued

    def process_document(self, doc_id: str) -> dict[str, Any] | None:
        """Run OCR -> LLM -> auto-file or hold for review synchronously for a single job."""
        doc = self.db.get_document(doc_id)
        if not doc:
            return None

        cfg = self.get_config()
        staged_orig_str = doc.get("staged_original_path") or ""
        staged_orig = Path(staged_orig_str) if staged_orig_str else None
        if not staged_orig or not staged_orig.is_file():
            src_str = doc.get("source_path") or ""
            if src_str and Path(src_str).is_file():
                doc_stage_dir = self.staging_dir / doc_id
                doc_stage_dir.mkdir(parents=True, exist_ok=True)
                staged_orig = doc_stage_dir / "original.pdf"
                shutil.copy2(src_str, staged_orig)
                self.db.update_document(doc_id, staged_original_path=str(staged_orig))
            else:
                self.db.update_document(doc_id, status="failed", error_message="Source PDF not found on disk.")
                self.db.add_event("error", "Source PDF not found on disk.", document_id=doc_id)
                return self.db.get_document(doc_id)

        self.db.update_document(doc_id, status="processing", error_message="", review_reasons="")
        self.db.add_event("info", f"Starting OCR for {doc['original_filename']}", document_id=doc_id)

        searchable_path = staged_orig.parent / "searchable.pdf"
        try:
            ocr_result = self.ocr_runner(staged_orig, searchable_path, cfg)
        except (OCRError, Exception) as exc:
            msg = f"OCR failed: {exc}"
            self.db.update_document(doc_id, status="failed", error_message=msg)
            self.db.add_event("error", msg, document_id=doc_id)
            return self.db.get_document(doc_id)

        if ocr_result.warning:
            self.db.add_event("warning", ocr_result.warning, document_id=doc_id)

        self.db.update_document(
            doc_id,
            staged_searchable_path=str(ocr_result.searchable_pdf_path),
            ocr_text=ocr_result.text,
            page_count=ocr_result.page_count,
        )
        model_label = cfg.llm_model.strip() or "llama.cpp (auto model)"
        self.db.add_event(
            "info",
            f"OCR finished ({ocr_result.page_count} page(s), {len(ocr_result.text)} chars). Calling {model_label}...",
            document_id=doc_id,
        )

        # Call llama.cpp LLM
        llm_input = extract_text_for_llm(ocr_result.text, max_chars=cfg.max_ocr_chars_for_llm)
        try:
            meta, raw_json = self.llm_extractor(llm_input, doc["original_filename"], cfg)
        except (LLMError, Exception) as exc:
            msg = f"LLM extraction failed: {exc}"
            self.db.update_document(
                doc_id,
                status="needs_review",
                error_message=msg,
                review_reasons=msg,
            )
            self.db.add_event("warning", f"{msg} — moved to Review Queue.", document_id=doc_id)
            return self.db.get_document(doc_id)

        self.db.update_document(
            doc_id,
            doc_date=meta.date,
            sender=meta.sender,
            document_type=meta.document_type,
            subject=meta.subject,
            category=meta.category,
            language=meta.language,
            summary=meta.summary,
            confidence=meta.confidence,
            llm_reasoning=meta.reasoning,
            raw_llm_json=raw_json,
        )

        auto_ok, reasons = should_auto_file(meta, cfg, ocr_result.text)
        if auto_ok:
            return self._finalize_filing(doc_id, cfg)

        reason_text = "; ".join(reasons)
        self.db.update_document(doc_id, status="needs_review", review_reasons=reason_text)
        self.db.add_event("info", f"Held for review: {reason_text}", document_id=doc_id)
        return self.db.get_document(doc_id)

    def _finalize_filing(self, doc_id: str, cfg: AppConfig) -> dict[str, Any] | None:
        doc = self.db.get_document(doc_id)
        if not doc:
            return None

        pdf_to_file = Path(doc.get("staged_searchable_path") or doc.get("staged_original_path") or "")
        if not pdf_to_file.is_file():
            msg = "Staged searchable PDF is missing."
            self.db.update_document(doc_id, status="failed", error_message=msg)
            self.db.add_event("error", msg, document_id=doc_id)
            return self.db.get_document(doc_id)

        dest = render_destination_path(cfg, doc, base_dir=self.base_dir)
        source_path = Path(doc["source_path"]) if doc.get("source_path") else None

        try:
            final_path = safe_file_document(
                pdf_to_file,
                dest,
                source_path=source_path,
                delete_original=cfg.delete_original_after_filing,
            )
        except Exception as exc:
            msg = f"Filing failed: {exc}"
            self.db.update_document(doc_id, status="needs_review", error_message=msg, review_reasons=msg)
            self.db.add_event("error", msg, document_id=doc_id)
            return self.db.get_document(doc_id)

        # Clean up staging files for this job
        stage_dir = self.staging_dir / doc_id
        if stage_dir.is_dir():
            shutil.rmtree(stage_dir, ignore_errors=True)

        self.db.update_document(
            doc_id,
            status="filed",
            filed_path=str(final_path),
            filed_at=utc_now_iso(),
            staged_original_path=None,
            staged_searchable_path=None,
            error_message="",
            review_reasons="",
        )
        self.db.add_event("info", f"Filed to {final_path}", document_id=doc_id)
        return self.db.get_document(doc_id)

    def approve_and_file(self, doc_id: str, overrides: dict[str, Any]) -> dict[str, Any]:
        """Apply user-edited metadata and file the searchable PDF."""
        doc = self.db.get_document(doc_id)
        if not doc:
            raise KeyError(f"Document not found: {doc_id}")
        if doc["status"] == "filed":
            return doc

        update_fields = {}
        for field in ("doc_date", "sender", "document_type", "subject", "category", "language", "summary"):
            if field in overrides and overrides[field] is not None:
                update_fields[field] = str(overrides[field]).strip()
        if "date" in overrides and overrides["date"] is not None:
            update_fields["doc_date"] = str(overrides["date"]).strip()

        if update_fields:
            self.db.update_document(doc_id, **update_fields)

        cfg = self.get_config()
        result = self._finalize_filing(doc_id, cfg)
        return result or doc

    def rerun_llm(self, doc_id: str) -> dict[str, Any]:
        """Re-run llama.cpp LLM extraction on already-extracted OCR text and keep document in Review Queue."""
        doc = self.db.get_document(doc_id)
        if not doc:
            raise KeyError(f"Document not found: {doc_id}")
        ocr_text = (doc.get("ocr_text") or "").strip()
        if not ocr_text:
            return self.retry_document(doc_id)

        cfg = self.get_config()
        llm_input = extract_text_for_llm(ocr_text, max_chars=cfg.max_ocr_chars_for_llm)
        model_label = cfg.llm_model.strip() or "llama.cpp (auto model)"
        self.db.add_event("info", f"Re-running LLM ({model_label})...", document_id=doc_id)
        meta, raw_json = self.llm_extractor(llm_input, doc["original_filename"], cfg)
        _, reasons = should_auto_file(meta, cfg, ocr_text)
        updated = self.db.update_document(
            doc_id,
            status="needs_review",
            doc_date=meta.date,
            sender=meta.sender,
            document_type=meta.document_type,
            subject=meta.subject,
            category=meta.category,
            language=meta.language,
            summary=meta.summary,
            confidence=meta.confidence,
            llm_reasoning=meta.reasoning,
            raw_llm_json=raw_json,
            error_message="",
            review_reasons="; ".join(reasons),
        )
        self.db.add_event("info", f"LLM re-run completed (confidence {meta.confidence:.2f})", document_id=doc_id)
        return updated or doc

    def retry_document(self, doc_id: str) -> dict[str, Any]:
        """Re-queue a failed or review document for full pipeline execution."""
        doc = self.db.get_document(doc_id)
        if not doc:
            raise KeyError(f"Document not found: {doc_id}")
        updated = self.db.update_document(doc_id, status="queued", error_message="", review_reasons="")
        self.db.add_event("info", "Re-queued for full OCR + LLM processing", document_id=doc_id)
        self._queue.put(doc_id)
        return updated or doc

    def dismiss_document(self, doc_id: str, *, delete_source: bool = False) -> dict[str, Any]:
        """Dismiss a document from the review/failed queue and clean up staging."""
        doc = self.db.get_document(doc_id)
        if not doc:
            raise KeyError(f"Document not found: {doc_id}")

        if delete_source and doc.get("source_path"):
            src = Path(doc["source_path"])
            if src.is_file():
                src.unlink()

        stage_dir = self.staging_dir / doc_id
        if stage_dir.is_dir():
            shutil.rmtree(stage_dir, ignore_errors=True)

        updated = self.db.update_document(
            doc_id,
            status="dismissed",
            staged_original_path=None,
            staged_searchable_path=None,
        )
        self.db.add_event("info", "Document dismissed", document_id=doc_id)
        return updated or doc

    def preview_destination(self, metadata: dict[str, Any]) -> str:
        cfg = self.get_config()
        return str(render_destination_path(cfg, metadata, base_dir=self.base_dir))
