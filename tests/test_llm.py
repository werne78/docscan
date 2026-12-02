"""Tests for Strata (OpenAI-compatible) LLM client, URL handling, and JSON parsing."""

from __future__ import annotations

import json

import httpx

from docscan.config import AppConfig, build_strata_base_url
from docscan.llm import (
    build_json_schema,
    check_strata_connection,
    extract_metadata,
    parse_llm_response,
)


def test_build_strata_base_url_variants() -> None:
    assert build_strata_base_url("192.168.1.50", 8080) == "http://192.168.1.50:8080"
    assert build_strata_base_url("http://192.168.1.50", 8085) == "http://192.168.1.50:8085"
    assert build_strata_base_url("https://strata.local", 8443) == "https://strata.local:8443"
    assert build_strata_base_url("http://10.0.0.5:9000/v1", 8080) == "http://10.0.0.5:9000"
    assert build_strata_base_url("::1", 8080) == "http://[::1]:8080"


def test_parse_llm_response_handles_thinking_fences_and_normalization() -> None:
    raw = """<think>Analyzing invoice header and tax year...</think>
    ```json
    {
      "date": "2026-01-19",
      "sender": "Finanzamt München",
      "document_type": "Bescheid",
      "subject": "Einkommensteuerbescheid 2025",
      "category": "taxes",
      "language": "DE",
      "summary": "Steuerbescheid für das Jahr 2025 mit Erstattung.",
      "confidence": 1.25,
      "reasoning": "Eindeutiges Datum und Absender."
    }
    ```"""
    meta = parse_llm_response(raw, ["Invoices", "Taxes", "Misc"])
    assert meta.category == "Taxes"
    assert meta.language == "de"
    assert meta.confidence == 1.0
    assert meta.date == "2026-01-19"


def test_extract_metadata_with_mocked_strata() -> None:
    cfg = AppConfig(
        strata_host="192.168.1.50",
        strata_port=8085,
        strata_api_key="secret-token",
        strata_model="qwen-flash-next",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "http://192.168.1.50:8085/v1/chat/completions"
        assert request.headers.get("authorization") == "Bearer secret-token"
        payload = json.loads(request.content.decode("utf-8"))
        assert payload["model"] == "qwen-flash-next"
        assert payload["response_format"]["type"] == "json_schema"
        assert payload["response_format"]["json_schema"]["schema"] == build_json_schema(cfg.categories)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": json.dumps(
                                {
                                    "date": "2026-02-10",
                                    "sender": "Allianz",
                                    "document_type": "Rechnung",
                                    "subject": "Haftpflicht Beitrag 2026",
                                    "category": "Insurance",
                                    "language": "de",
                                    "summary": "Jahresbeitrag 89,00 EUR fällig zum 01.03.2026.",
                                    "confidence": 0.94,
                                    "reasoning": "All fields clearly visible.",
                                }
                            ),
                        }
                    }
                ]
            },
        )

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport) as client:
        meta, raw = extract_metadata("Allianz Rechnung 10.02.2026 Haftpflicht", "scan_01.pdf", cfg, client=client)

    assert meta.sender == "Allianz"
    assert meta.category == "Insurance"
    assert meta.confidence == 0.94
    assert "Allianz" in raw


def test_extract_metadata_auto_discovers_model_and_falls_back_on_response_format() -> None:
    cfg = AppConfig(strata_host="10.0.0.12", strata_port=8080, strata_model="")
    seen_calls: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            seen_calls.append(("models", None))
            return httpx.Response(200, json={"data": [{"id": "qwen3.8-flash-next"}]})

        assert request.url.path == "/v1/chat/completions"
        payload = json.loads(request.content.decode("utf-8"))
        assert payload["model"] == "qwen3.8-flash-next"
        rf = payload.get("response_format", {}).get("type") if "response_format" in payload else None
        seen_calls.append(("chat", rf))

        if rf == "json_schema":
            return httpx.Response(400, json={"error": "json_schema not supported"})

        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": json.dumps(
                                {
                                    "date": "2026-05-03",
                                    "sender": "Telekom",
                                    "document_type": "Rechnung",
                                    "subject": "Internet Mai 2026",
                                    "category": "Invoices",
                                    "language": "de",
                                    "summary": "Monatsrechnung.",
                                    "confidence": 0.91,
                                    "reasoning": "Clear header.",
                                }
                            ),
                        }
                    }
                ]
            },
        )

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport) as client:
        meta, _ = extract_metadata("Telekom Rechnung 03.05.2026", "scan_02.pdf", cfg, client=client)

    assert seen_calls == [("models", None), ("chat", "json_schema"), ("chat", "json_object")]
    assert meta.sender == "Telekom"
    assert meta.category == "Invoices"


def test_strata_connection_lists_models() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "http://192.168.1.99:8080/v1/models"
        return httpx.Response(200, json={"data": [{"id": "model-a"}, {"id": "model-b"}]})

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport) as client:
        res = check_strata_connection("192.168.1.99", 8080, client=client)

    assert res["ok"] is True
    assert res["base_url"] == "http://192.168.1.99:8080"
    assert res["models"] == ["model-a", "model-b"]
