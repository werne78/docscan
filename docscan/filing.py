"""Template rendering, Windows-safe filename sanitization, routing, and crash-safe filing."""

from __future__ import annotations

import os
import re
import shutil
from datetime import date as date_cls
from pathlib import Path
from typing import Any

from docscan.config import AppConfig, resolve_app_path
from docscan.llm import ExtractedMetadata

WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
}

INVALID_WIN_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
MULTI_SPACE = re.compile(r"\s+")
DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")


def is_valid_iso_date(value: str) -> bool:
    m = DATE_RE.match((value or "").strip())
    if not m:
        return False
    try:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        date_cls(y, mo, d)
        return 1900 <= y <= 2100
    except ValueError:
        return False


def sanitize_segment(text: str, *, max_len: int = 60, fallback: str = "Unknown", keep_spaces: bool = False) -> str:
    """Sanitize a single path or filename component for Windows NTFS safety."""
    cleaned = (text or "").strip()
    cleaned = INVALID_WIN_CHARS.sub(" ", cleaned)
    cleaned = cleaned.replace("..", " ")
    if keep_spaces:
        cleaned = MULTI_SPACE.sub(" ", cleaned).strip(" ._-")
    else:
        cleaned = MULTI_SPACE.sub("-", cleaned).strip(" ._-")
        cleaned = re.sub(r"-{2,}", "-", cleaned)
        cleaned = re.sub(r"_{2,}", "_", cleaned)

    if not cleaned:
        cleaned = fallback

    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip(" ._-")
    if not cleaned:
        cleaned = fallback

    stem_upper = cleaned.split(".")[0].upper()
    if stem_upper in WINDOWS_RESERVED_NAMES:
        cleaned = f"_{cleaned}"
    return cleaned


def _template_vars(metadata: dict[str, Any]) -> dict[str, str]:
    raw_date = str(metadata.get("date") or metadata.get("doc_date") or "").strip()
    if is_valid_iso_date(raw_date):
        year, month, _ = raw_date.split("-")
        safe_date = raw_date
    else:
        year = "UnknownYear"
        month = "00"
        safe_date = "0000-00-00"

    return {
        "date": safe_date,
        "year": year,
        "month": month,
        "sender": sanitize_segment(str(metadata.get("sender", "")), max_len=45, fallback="UnknownSender"),
        "subject": sanitize_segment(str(metadata.get("subject", "")), max_len=65, fallback="Document"),
        "document_type": sanitize_segment(str(metadata.get("document_type", "")), max_len=35, fallback="Document"),
        "category": sanitize_segment(str(metadata.get("category", "")), max_len=40, fallback="Misc", keep_spaces=True),
        "language": sanitize_segment(str(metadata.get("language", "")), max_len=10, fallback="other"),
    }


class _SafeDict(dict):
    def __missing__(self, key: str) -> str:
        return "Unknown"


def render_destination_path(
    cfg: AppConfig,
    metadata: dict[str, Any],
    *,
    base_dir: Path | None = None,
) -> Path:
    """Render the full destination Path inside output_dir safely."""
    output_root = resolve_app_path(cfg.output_dir, base_dir=base_dir)
    variables = _SafeDict(_template_vars(metadata))

    raw_folder = cfg.folder_template.format_map(variables)
    folder_parts = [
        sanitize_segment(part, max_len=50, fallback="Misc", keep_spaces=True)
        for part in re.split(r"[/\\]+", raw_folder)
        if part.strip() and part.strip() not in (".", "..")
    ]

    raw_filename = cfg.filename_template.format_map(variables).strip()
    if raw_filename.lower().endswith(".pdf"):
        stem = raw_filename[:-4]
    else:
        stem = raw_filename
    safe_stem = sanitize_segment(stem, max_len=140, fallback="Document", keep_spaces=False)
    filename = f"{safe_stem}.pdf"

    dest = output_root.joinpath(*folder_parts, filename).resolve()

    # Defense-in-depth: guarantee destination stays strictly within output_root
    output_root_resolved = output_root.resolve()
    try:
        dest.relative_to(output_root_resolved)
    except ValueError as exc:
        raise ValueError(f"Rendered destination escapes output_dir: {dest}") from exc

    return dest


def resolve_collision(dest_path: Path) -> Path:
    """Never overwrite an existing filed PDF; append _2, _3, ... if needed."""
    if not dest_path.exists():
        return dest_path
    stem = dest_path.stem
    suffix = dest_path.suffix
    parent = dest_path.parent
    counter = 2
    while True:
        candidate = parent / f"{stem}_{counter}{suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def should_auto_file(
    metadata: ExtractedMetadata,
    cfg: AppConfig,
    ocr_text: str,
) -> tuple[bool, list[str]]:
    """Evaluate whether extracted metadata is complete and confident enough for automatic filing."""
    reasons: list[str] = []

    if len((ocr_text or "").strip()) < 30:
        reasons.append("OCR extracted very little text (< 30 chars)")

    if metadata.confidence < cfg.confidence_threshold:
        reasons.append(
            f"Confidence {metadata.confidence:.2f} is below threshold {cfg.confidence_threshold:.2f}"
        )

    if not is_valid_iso_date(metadata.date):
        reasons.append(f"Missing or invalid document date ('{metadata.date}')")

    sender_clean = (metadata.sender or "").strip().lower()
    if not sender_clean or sender_clean in ("unknown", "unbekannt", "n/a", "none"):
        reasons.append("Sender could not be identified")

    if not (metadata.subject or "").strip():
        reasons.append("Subject is empty")

    if cfg.categories and metadata.category not in cfg.categories:
        reasons.append(f"Category '{metadata.category}' is not in configured categories")

    return (len(reasons) == 0, reasons)


def safe_file_document(
    searchable_pdf: Path,
    dest_path: Path,
    *,
    source_path: Path | None = None,
    delete_original: bool = True,
) -> Path:
    """Atomically write searchable PDF to destination and only then delete original."""
    if not searchable_pdf.is_file() or searchable_pdf.stat().st_size == 0:
        raise FileNotFoundError(f"Searchable PDF is missing or empty: {searchable_pdf}")

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    final_path = resolve_collision(dest_path)
    tmp_path = final_path.with_name(f".{final_path.name}.tmp")

    try:
        shutil.copy2(searchable_pdf, tmp_path)
        if not tmp_path.is_file() or tmp_path.stat().st_size == 0:
            raise IOError("Temporary destination PDF write produced an empty file")
        os.replace(tmp_path, final_path)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise

    # Verify final file is intact before deleting original
    if not final_path.is_file() or final_path.stat().st_size == 0:
        raise IOError(f"Destination file verification failed: {final_path}")

    if delete_original and source_path is not None and source_path.is_file():
        if source_path.resolve() != final_path.resolve():
            source_path.unlink()

    return final_path
