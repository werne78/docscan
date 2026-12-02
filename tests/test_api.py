"""Tests for DocScan FastAPI endpoints."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from docscan.api import create_app


def test_api_config_stats_and_preview_path(tmp_path: Path) -> None:
    app = create_app(base_dir=tmp_path, config_path=tmp_path / "config.json", start_watcher=False)
    with TestClient(app) as client:
        stats = client.get("/api/stats")
        assert stats.status_code == 200
        assert stats.json()["counts"]["total"] == 0

        cfg_resp = client.get("/api/config")
        assert cfg_resp.status_code == 200
        cfg = cfg_resp.json()
        assert cfg["strata_host"] == "127.0.0.1"
        assert cfg["strata_port"] == 8080
        assert cfg["strata_model"] == ""
        assert cfg["ocr_languages"] == "deu+eng"

        preview = client.post(
            "/api/preview-path",
            json={
                "doc_date": "2026-08-19",
                "sender": "Stadtwerke",
                "subject": "Strom Jahresabrechnung",
                "category": "Housing",
            },
        )
        assert preview.status_code == 200
        dest = preview.json()["destination_path"]
        assert dest.endswith(r"Housing\2026\2026-08-19_Stadtwerke_Strom-Jahresabrechnung.pdf")

        # Update Strata IP, port, model, and threshold via PUT
        cfg["strata_host"] = "192.168.1.42"
        cfg["strata_port"] = 8085
        cfg["strata_model"] = "qwen3.8-flash-next"
        cfg["confidence_threshold"] = 0.75
        put_resp = client.put("/api/config", json=cfg)
        assert put_resp.status_code == 200
        saved = put_resp.json()
        assert saved["strata_host"] == "192.168.1.42"
        assert saved["strata_port"] == 8085
        assert saved["strata_model"] == "qwen3.8-flash-next"
        assert saved["confidence_threshold"] == 0.75

        # Static web UI index served cleanly with Strata controls
        ui = client.get("/")
        assert ui.status_code == 200
        assert "DocScan" in ui.text
        assert "Strata LLM" in ui.text
