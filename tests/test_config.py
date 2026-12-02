"""Tests for config loading and bundled portable Tesseract discovery."""

from __future__ import annotations

from pathlib import Path

from docscan.config import AppConfig, find_tesseract_exe, load_config, save_config


def test_find_tesseract_prefers_bundled_vendor_binary(tmp_path: Path) -> None:
    bundled = tmp_path / "vendor" / "tesseract" / "tesseract.exe"
    bundled.parent.mkdir(parents=True)
    bundled.write_bytes(b"fake-exe")

    found = find_tesseract_exe("", base_dir=tmp_path)
    assert found == str(bundled.resolve())


def test_load_config_handles_utf8_bom_and_ignores_legacy_keys(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(
        '{"watch_dir": "custom_in", "ollama_url": "http://old:11434", "strata_host": "10.0.0.5", "strata_port": 8090}',
        encoding="utf-8-sig",
    )
    cfg = load_config(cfg_path)
    assert cfg.watch_dir == "custom_in"
    assert cfg.strata_host == "10.0.0.5"
    assert cfg.strata_port == 8090

    save_config(AppConfig(strata_host="192.168.1.10", strata_port=8081), cfg_path)
    reloaded = load_config(cfg_path)
    assert reloaded.strata_host == "192.168.1.10"
    assert reloaded.strata_port == 8081
