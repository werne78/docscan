"""Configuration management for DocScan."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import List
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, model_validator

DEFAULT_CATEGORIES: List[str] = [
    "Invoices",
    "Banking",
    "Insurance",
    "Taxes",
    "Health",
    "Housing",
    "Employment",
    "Government",
    "Contracts",
    "Misc",
]


class AppConfig(BaseModel):
    """Persistent application configuration."""

    watch_dir: str = Field(default="data/inbox", description="Folder watched for incoming scanned PDFs")
    output_dir: str = Field(default="data/filed", description="Root folder where searchable PDFs are filed")
    data_dir: str = Field(default="data/.docscan", description="Internal folder for SQLite DB and staging files")

    folder_template: str = Field(default="{category}/{year}", description="Relative destination subfolder template")
    filename_template: str = Field(
        default="{date}_{sender}_{subject}.pdf",
        description="Destination filename template",
    )
    categories: List[str] = Field(default_factory=lambda: list(DEFAULT_CATEGORIES))

    llm_host: str = Field(
        default="127.0.0.1",
        description="llama.cpp (llama-server) IP address, hostname, or URL",
    )
    llm_port: int = Field(
        default=8080,
        ge=1,
        le=65535,
        description="llama.cpp server port number",
    )
    llm_api_key: str = Field(
        default="",
        description="Optional Bearer API key if llama-server uses --api-key",
    )
    llm_model: str = Field(
        default="",
        description="Model ID/alias served by llama.cpp (leave blank to auto-detect from /v1/models)",
    )
    llm_timeout_seconds: int = Field(default=180, ge=10, le=1200)

    @model_validator(mode="before")
    @classmethod
    def _migrate_legacy_strata_keys(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        migrated = dict(data)
        legacy_map = {
            "strata_host": "llm_host",
            "strata_port": "llm_port",
            "strata_api_key": "llm_api_key",
            "strata_model": "llm_model",
            "strata_timeout_seconds": "llm_timeout_seconds",
        }
        for old_key, new_key in legacy_map.items():
            if old_key in migrated and new_key not in migrated:
                migrated[new_key] = migrated[old_key]
        return migrated

    confidence_threshold: float = Field(default=0.80, ge=0.0, le=1.0)
    ocr_languages: str = Field(default="deu+eng")
    ocr_deskew: bool = Field(default=True)
    ocr_rotate_pages: bool = Field(default=True)
    ocr_skip_text: bool = Field(default=True)

    tesseract_path: str = Field(default="", description="Optional explicit path to tesseract.exe")
    ghostscript_path: str = Field(default="", description="Optional explicit path to gswin64c.exe")

    delete_original_after_filing: bool = Field(default=True)
    max_ocr_chars_for_llm: int = Field(default=12000, ge=1000, le=60000)

    host: str = Field(default="127.0.0.1")
    port: int = Field(default=8765, ge=1024, le=65535)
    auto_watch: bool = Field(default=True)


def build_llm_base_url(host: str, port: int | None = None) -> str:
    """Normalize a llama.cpp IP/hostname/URL and port into a clean base URL (without trailing /v1)."""
    raw = (host or "").strip().rstrip("/")
    if not raw:
        raw = "127.0.0.1"

    # Handle bare IPv6 literals like "::1"
    if "://" not in raw:
        if ":" in raw and not raw.startswith("[") and raw.count(":") > 1:
            raw = f"http://[{raw}]"
        else:
            raw = f"http://{raw}"

    parsed = urlsplit(raw)
    scheme = parsed.scheme or "http"
    hostname = parsed.hostname or "127.0.0.1"
    effective_port = parsed.port if parsed.port is not None else port

    host_part = f"[{hostname}]" if ":" in hostname else hostname
    netloc = f"{host_part}:{effective_port}" if effective_port else host_part

    path = (parsed.path or "").rstrip("/")
    if path.endswith("/v1"):
        path = path[:-3].rstrip("/")

    return f"{scheme}://{netloc}{path}"


def get_project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def get_config_path(base_dir: Path | None = None) -> Path:
    root = base_dir or get_project_root()
    return root / "config.json"


def resolve_app_path(path_str: str, base_dir: Path | None = None) -> Path:
    p = Path(path_str)
    if p.is_absolute():
        return p
    root = base_dir or get_project_root()
    return (root / p).resolve()


def load_config(config_path: Path | None = None) -> AppConfig:
    path = config_path or get_config_path()
    if path.exists():
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
        return AppConfig.model_validate(raw)
    cfg = AppConfig()
    save_config(cfg, path)
    return cfg


def save_config(cfg: AppConfig, config_path: Path | None = None) -> None:
    path = config_path or get_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(cfg.model_dump_json(indent=2), encoding="utf-8")
    os.replace(tmp, path)


def find_tesseract_exe(configured_path: str = "", base_dir: Path | None = None) -> str | None:
    if configured_path and Path(configured_path).is_file():
        return str(Path(configured_path).resolve())

    # Prefer bundled portable Tesseract inside <app_root>/vendor/tesseract/
    root = base_dir or get_project_root()
    bundled = root / "vendor" / "tesseract" / "tesseract.exe"
    if bundled.is_file():
        return str(bundled.resolve())

    found = shutil.which("tesseract")
    if found:
        return found
    candidates = [
        Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe"),
        Path(r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe"),
        Path.home() / "AppData" / "Local" / "Programs" / "Tesseract-OCR" / "tesseract.exe",
    ]
    for c in candidates:
        if c.is_file():
            return str(c)
    return None


def find_ghostscript_exe(configured_path: str = "") -> str | None:
    if configured_path and Path(configured_path).is_file():
        return str(Path(configured_path).resolve())
    for name in ("gswin64c", "gswin32c", "gs"):
        found = shutil.which(name)
        if found:
            return found
    gs_root = Path(r"C:\Program Files\gs")
    if gs_root.is_dir():
        versions = sorted(gs_root.glob("gs*"), reverse=True)
        for v in versions:
            exe = v / "bin" / "gswin64c.exe"
            if exe.is_file():
                return str(exe)
    return None


def inject_tool_paths(cfg: AppConfig) -> dict[str, str | None]:
    """Ensure detected Tesseract, Ghostscript, and local tessdata are configured for OCRmyPDF."""
    tess = find_tesseract_exe(cfg.tesseract_path)
    gs = find_ghostscript_exe(cfg.ghostscript_path)
    current_path = os.environ.get("PATH", "")
    parts = current_path.split(os.pathsep) if current_path else []
    changed = False
    for exe in (tess, gs):
        if exe:
            parent = str(Path(exe).parent)
            if parent not in parts:
                parts.insert(0, parent)
                changed = True
    if changed:
        os.environ["PATH"] = os.pathsep.join(parts)

    local_tessdata = get_project_root() / "tessdata"
    if local_tessdata.is_dir() and any(local_tessdata.glob("*.traineddata")):
        os.environ["TESSDATA_PREFIX"] = str(local_tessdata)

    return {"tesseract": tess, "ghostscript": gs}
