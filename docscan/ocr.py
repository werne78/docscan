"""OCR & Searchable PDF processing using OCRmyPDF + Tesseract + pypdfium2."""

from __future__ import annotations

import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pypdfium2 as pdfium

from docscan.config import AppConfig, find_ghostscript_exe, find_tesseract_exe, inject_tool_paths


class OCRError(RuntimeError):
    """Raised when OCR or PDF text extraction fails."""


@dataclass
class OCRResult:
    searchable_pdf_path: Path
    text: str
    page_count: int
    used_ocr: bool
    warning: str = ""


def list_tesseract_languages(tesseract_exe: str | None) -> list[str]:
    if not tesseract_exe:
        return []
    try:
        proc = subprocess.run(
            [tesseract_exe, "--list-langs"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        lines = [line.strip() for line in (proc.stdout + "\n" + proc.stderr).splitlines()]
        langs: list[str] = []
        for line in lines:
            if not line or line.lower().startswith("list of available languages"):
                continue
            if " " not in line and len(line) <= 20:
                langs.append(line)
        return sorted(set(langs))
    except Exception:
        return []


def check_ocr_environment(cfg: AppConfig) -> dict:
    tools = inject_tool_paths(cfg)
    tess = tools["tesseract"] or find_tesseract_exe(cfg.tesseract_path)
    gs = tools["ghostscript"] or find_ghostscript_exe(cfg.ghostscript_path)
    langs = list_tesseract_languages(tess)
    requested = [l.strip() for l in cfg.ocr_languages.split("+") if l.strip()]
    missing_langs = [l for l in requested if l not in langs] if tess else requested

    ocrmypdf_ok = False
    try:
        import ocrmypdf  # noqa: F401

        ocrmypdf_ok = True
    except Exception:
        ocrmypdf_ok = False

    return {
        "tesseract_path": tess,
        "tesseract_ok": bool(tess),
        "ghostscript_path": gs,
        "ghostscript_ok": bool(gs),
        "ocrmypdf_ok": ocrmypdf_ok,
        "installed_languages": langs,
        "requested_languages": requested,
        "missing_languages": missing_langs,
        "ready": bool(tess and ocrmypdf_ok and not missing_langs),
    }


def extract_pdf_text(pdf_path: Path) -> tuple[str, int]:
    """Extract embedded text and page count from a PDF using pypdfium2."""
    doc = pdfium.PdfDocument(str(pdf_path))
    try:
        page_count = len(doc)
        pages_text: list[str] = []
        for idx in range(page_count):
            page = doc[idx]
            try:
                textpage = page.get_textpage()
                try:
                    page_txt = textpage.get_text_bounded().strip()
                finally:
                    textpage.close()
            finally:
                page.close()
            if page_txt:
                pages_text.append(f"--- Page {idx + 1} ---\n{page_txt}")
        return "\n\n".join(pages_text), page_count
    finally:
        doc.close()


def extract_text_for_llm(full_text: str, max_chars: int = 12000) -> str:
    """Truncate long documents while keeping header (first pages) and footer (last section)."""
    text = full_text.strip()
    if len(text) <= max_chars:
        return text
    head_len = int(max_chars * 0.78)
    tail_len = max_chars - head_len - 40
    return f"{text[:head_len]}\n\n[... middle truncated ...]\n\n{text[-tail_len:]}"


def _build_ocrmypdf_cmd(
    input_pdf: Path,
    output_pdf: Path,
    cfg: AppConfig,
    *,
    deskew: bool,
    languages: str,
) -> list[str]:
    cmd = [
        sys.executable,
        "-m",
        "ocrmypdf",
        "--language",
        languages,
        "--output-type",
        "pdf",
        "--optimize",
        "1",
    ]
    if cfg.ocr_skip_text:
        cmd.append("--skip-text")
    if cfg.ocr_rotate_pages:
        cmd.append("--rotate-pages")
    if deskew:
        cmd.append("--deskew")
    cmd.extend([str(input_pdf), str(output_pdf)])
    return cmd


def run_ocr(input_pdf: Path, output_pdf: Path, cfg: AppConfig) -> OCRResult:
    """Produce a searchable PDF via OCRmyPDF and return extracted text."""
    env_info = check_ocr_environment(cfg)
    output_pdf.parent.mkdir(parents=True, exist_ok=True)

    # Check if the PDF already has substantial text and OCR tools are missing
    existing_text, page_count = extract_pdf_text(input_pdf)

    if not env_info["tesseract_ok"] or not env_info["ocrmypdf_ok"]:
        if len(existing_text.strip()) >= 40:
            shutil.copy2(input_pdf, output_pdf)
            return OCRResult(
                searchable_pdf_path=output_pdf,
                text=existing_text,
                page_count=page_count,
                used_ocr=False,
                warning="OCR tools not fully available; used existing embedded PDF text.",
            )
        missing = []
        if not env_info["tesseract_ok"]:
            missing.append("Tesseract OCR")
        if not env_info["ocrmypdf_ok"]:
            missing.append("ocrmypdf Python package")
        raise OCRError(f"Missing OCR prerequisites: {', '.join(missing)}")

    # Filter languages gracefully if a requested pack is missing, recording a warning
    warning = ""
    languages = cfg.ocr_languages
    if env_info["missing_languages"]:
        available = [l for l in env_info["requested_languages"] if l in env_info["installed_languages"]]
        if not available:
            raise OCRError(
                f"Tesseract language pack(s) not installed: {', '.join(env_info['missing_languages'])}. "
                f"Installed: {', '.join(env_info['installed_languages'])}"
            )
        languages = "+".join(available)
        warning = (
            f"Missing Tesseract language(s): {', '.join(env_info['missing_languages'])}; "
            f"ran OCR with '{languages}'."
        )

    cmd = _build_ocrmypdf_cmd(input_pdf, output_pdf, cfg, deskew=cfg.ocr_deskew, languages=languages)
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600, check=False)

    # Retry once without --deskew if deskew caused an issue on an unusual PDF
    if proc.returncode not in (0, 6) and cfg.ocr_deskew:
        cmd_no_deskew = _build_ocrmypdf_cmd(input_pdf, output_pdf, cfg, deskew=False, languages=languages)
        proc = subprocess.run(cmd_no_deskew, capture_output=True, text=True, timeout=600, check=False)

    if proc.returncode == 6:
        # PriorOcrFoundError: PDF already has text
        shutil.copy2(input_pdf, output_pdf)
        text, pages = extract_pdf_text(output_pdf)
        return OCRResult(
            searchable_pdf_path=output_pdf,
            text=text,
            page_count=pages,
            used_ocr=False,
            warning=warning,
        )

    if proc.returncode != 0 or not output_pdf.exists():
        # If the PDF already had text (e.g. encrypted/signed PDF), fall back cleanly rather than crashing
        if len(existing_text.strip()) >= 40:
            shutil.copy2(input_pdf, output_pdf)
            err_tail = (proc.stderr or proc.stdout or "").strip()[-400:]
            return OCRResult(
                searchable_pdf_path=output_pdf,
                text=existing_text,
                page_count=page_count,
                used_ocr=False,
                warning=f"OCRmyPDF skipped ({err_tail}); kept existing PDF text.",
            )
        err_msg = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
        raise OCRError(f"OCRmyPDF failed: {err_msg[-800:]}")

    text, pages = extract_pdf_text(output_pdf)
    return OCRResult(
        searchable_pdf_path=output_pdf,
        text=text,
        page_count=pages,
        used_ocr=True,
        warning=warning,
    )
