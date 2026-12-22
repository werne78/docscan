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
        assert cfg["llm_host"] == "127.0.0.1"
        assert cfg["llm_port"] == 8080
        assert cfg["llm_model"] == ""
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

        # Update llama.cpp IP, port, model, and threshold via PUT
        cfg["llm_host"] = "192.168.1.42"
        cfg["llm_port"] = 8085
        cfg["llm_model"] = "unsloth/gemma-4-12b-it-GGUF:UD-Q4_K_XL"
        cfg["confidence_threshold"] = 0.75
        put_resp = client.put("/api/config", json=cfg)
        assert put_resp.status_code == 200
        saved = put_resp.json()
        assert saved["llm_host"] == "192.168.1.42"
        assert saved["llm_port"] == 8085
        assert saved["llm_model"] == "unsloth/gemma-4-12b-it-GGUF:UD-Q4_K_XL"
        assert saved["confidence_threshold"] == 0.75

        # Static web UI index served cleanly with llama.cpp controls
        ui = client.get("/")
        assert ui.status_code == 200
        assert "DocScan" in ui.text
        assert "llama.cpp LLM" in ui.text
