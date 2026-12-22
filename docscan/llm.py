"""llama.cpp (llama-server OpenAI-compatible) LLM metadata extraction with JSON Schema output and fallback."""

from __future__ import annotations

import json
import re
from typing import Any

import httpx
from pydantic import BaseModel, Field

from docscan.config import AppConfig, build_llm_base_url


class LLMError(RuntimeError):
    """Raised when llama.cpp inference fails or returns unusable data."""


class ExtractedMetadata(BaseModel):
    date: str = Field(default="", description="Document date in YYYY-MM-DD format, or empty string if unknown")
    sender: str = Field(default="", description="Concise sender name (organization or person)")
    document_type: str = Field(default="", description="Type of document, e.g. Invoice, Letter, Contract, Statement")
    subject: str = Field(default="", description="Concise 2-5 word topic/subject in the document's language")
    category: str = Field(default="", description="Best matching category from the user's configured list")
    language: str = Field(default="other", description="ISO-639-1 code: de, en, or other")
    summary: str = Field(default="", description="1-2 sentence summary of the document")
    confidence: float = Field(default=0.0, ge=0.0, le=1.0, description="Overall extraction confidence 0.0-1.0")
    reasoning: str = Field(default="", description="Brief note on extraction quality or any ambiguity")


def build_json_schema(categories: list[str]) -> dict[str, Any]:
    cat_prop: dict[str, Any] = {"type": "string"}
    if categories:
        cat_prop["enum"] = categories
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "date": {"type": "string"},
            "sender": {"type": "string"},
            "document_type": {"type": "string"},
            "subject": {"type": "string"},
            "category": cat_prop,
            "language": {"type": "string", "enum": ["de", "en", "other"]},
            "summary": {"type": "string"},
            "confidence": {"type": "number"},
            "reasoning": {"type": "string"},
        },
        "required": [
            "date",
            "sender",
            "document_type",
            "subject",
            "category",
            "language",
            "summary",
            "confidence",
            "reasoning",
        ],
    }


def build_system_prompt(categories: list[str]) -> str:
    cats = ", ".join(categories) if categories else "Misc"
    return (
        "You are a precise personal document filing assistant processing OCR text from scanned "
        "German and English letters, invoices, bank statements, insurance policies, tax notices, and contracts.\n"
        "Respond ONLY with a single valid JSON object (no markdown fences, no commentary) with these exact keys:\n"
        '{"date": "YYYY-MM-DD", "sender": "...", "document_type": "...", "subject": "...", '
        '"category": "...", "language": "de|en|other", "summary": "...", "confidence": 0.0, "reasoning": "..."}\n\n'
        "Rules:\n"
        "1. date: Extract the document's issue date (Datum, Rechnungsdatum, Date, Ausstellungsdatum) "
        "formatted strictly as YYYY-MM-DD. Do NOT use due dates or birth dates unless no issue date exists. "
        'If no date is present, return an empty string "".\n'
        '2. sender: Short, clean organization or person name who sent the document (e.g., "Allianz", '
        '"Telekom", "Finanzamt", "ING", "Stadtwerke"). Omit legal suffixes like GmbH, AG, e.V., Inc. '
        "unless needed to disambiguate. Do NOT put the recipient's name.\n"
        '3. document_type: Concise document type in the document\'s language (e.g., "Rechnung", "Bescheid", '
        '"Vertrag", "Kontoauszug", "Mahnung", "Invoice", "Letter", "Statement").\n'
        "4. subject: Concise, filename-friendly 2 to 5 word topic in the document's language "
        '(e.g., "KFZ Versicherung Beitrag", "Stromabrechnung 2025", "Internet Invoice"). '
        "Avoid repeating the date or sender.\n"
        f"5. category: Choose EXACTLY ONE category from this list: [{cats}].\n"
        '6. language: "de" for German, "en" for English, or "other".\n'
        "7. summary: 1 to 2 concise sentences summarizing key facts (amounts, deadlines, reference numbers).\n"
        "8. confidence: Number from 0.0 to 1.0 reflecting how certain you are about date, sender, subject, and category. "
        "Set confidence <= 0.65 if OCR text is garbled/too short, or if date or sender is missing or ambiguous.\n"
        "9. reasoning: One short sentence noting any ambiguity or confirming why the classification is clear."
    )


def _auth_headers(api_key: str) -> dict[str, str]:
    key = (api_key or "").strip()
    return {"Authorization": f"Bearer {key}"} if key else {}


def _strip_thinking_and_fences(raw: str) -> str:
    cleaned = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL | re.IGNORECASE).strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def parse_llm_response(raw_content: str, categories: list[str]) -> ExtractedMetadata:
    """Parse and normalize the JSON content returned by llama.cpp."""
    cleaned = _strip_thinking_and_fences(raw_content)
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
        if not match:
            raise LLMError(f"Model returned invalid JSON: {exc}") from exc
        try:
            data = json.loads(match.group(0))
        except json.JSONDecodeError as exc2:
            raise LLMError(f"Model returned invalid JSON: {exc2}") from exc2

    if not isinstance(data, dict):
        raise LLMError("Model output JSON was not an object.")

    # Clamp confidence defensively
    try:
        conf = float(data.get("confidence", 0.0))
    except (TypeError, ValueError):
        conf = 0.0
    data["confidence"] = max(0.0, min(1.0, conf))

    # Normalize category case-insensitively to configured list
    raw_cat = str(data.get("category", "")).strip()
    if categories:
        cat_map = {c.lower(): c for c in categories}
        if raw_cat.lower() in cat_map:
            data["category"] = cat_map[raw_cat.lower()]

    # Normalize language
    lang = str(data.get("language", "other")).strip().lower()
    data["language"] = lang if lang in ("de", "en", "other") else "other"

    return ExtractedMetadata.model_validate(data)


def fetch_llm_models(
    base_url: str,
    *,
    api_key: str = "",
    client: httpx.Client | None = None,
    timeout: float = 5.0,
) -> list[str]:
    """Query GET /v1/models on llama.cpp (llama-server) and return available model IDs."""
    url = f"{base_url.rstrip('/')}/v1/models"
    owns_client = client is None
    http = client or httpx.Client(timeout=timeout)
    try:
        resp = http.get(url, headers=_auth_headers(api_key))
        resp.raise_for_status()
        body = resp.json()
    finally:
        if owns_client:
            http.close()

    models: list[str] = []
    if isinstance(body, dict):
        items = body.get("data")
        if not isinstance(items, list):
            items = body.get("models")
        if isinstance(items, list):
            for item in items:
                if isinstance(item, str) and item.strip():
                    models.append(item.strip())
                elif isinstance(item, dict):
                    mid = item.get("id") or item.get("name") or item.get("model")
                    if isinstance(mid, str) and mid.strip():
                        models.append(mid.strip())
    return models


def _resolve_model_id(cfg: AppConfig, base_url: str, http: httpx.Client) -> str:
    configured = (cfg.llm_model or "").strip()
    if configured and configured.lower() != "auto":
        return configured

    try:
        models = fetch_llm_models(base_url, api_key=cfg.llm_api_key, client=http)
    except httpx.HTTPError as exc:
        raise LLMError(f"Failed to query available models from llama.cpp at {base_url}/v1/models: {exc}") from exc

    if not models:
        raise LLMError(
            f"No model is configured and {base_url}/v1/models returned no available models. "
            "Configure a model name in Settings or ensure llama-server has loaded a model."
        )
    return models[0]


def _extract_choice_content(body: Any) -> str:
    if not isinstance(body, dict):
        return ""
    choices = body.get("choices")
    if isinstance(choices, list) and choices:
        first = choices[0]
        if isinstance(first, dict):
            msg = first.get("message")
            if isinstance(msg, dict):
                content = msg.get("content", "")
                if isinstance(content, str):
                    return content
                if isinstance(content, list):
                    return "".join(
                        str(part.get("text", ""))
                        for part in content
                        if isinstance(part, dict) and part.get("type") in ("text", "output_text")
                    )
            if isinstance(first.get("text"), str):
                return first["text"]
    return ""


def extract_metadata(
    ocr_text: str,
    original_filename: str,
    cfg: AppConfig,
    *,
    client: httpx.Client | None = None,
) -> tuple[ExtractedMetadata, str]:
    """Call llama.cpp OpenAI-compatible /v1/chat/completions to extract document metadata."""
    base_url = build_llm_base_url(cfg.llm_host, cfg.llm_port)
    url = f"{base_url}/v1/chat/completions"
    headers = _auth_headers(cfg.llm_api_key)

    owns_client = client is None
    http = client or httpx.Client(timeout=cfg.llm_timeout_seconds)
    try:
        model_id = _resolve_model_id(cfg, base_url, http)
        base_payload: dict[str, Any] = {
            "model": model_id,
            "stream": False,
            "temperature": 0.1,
            "messages": [
                {"role": "system", "content": build_system_prompt(cfg.categories)},
                {
                    "role": "user",
                    "content": (
                        f"Original filename: {original_filename}\n\n"
                        f"OCR text:\n{ocr_text}"
                    ),
                },
            ],
        }

        # Try strict json_schema (GBNF-constrained in llama.cpp) first, falling back gracefully
        attempts: list[dict[str, Any] | None] = [
            {
                "type": "json_schema",
                "json_schema": {
                    "name": "document_metadata",
                    "strict": True,
                    "schema": build_json_schema(cfg.categories),
                },
            },
            {"type": "json_object"},
            None,
        ]

        body: Any = None
        last_exc: Exception | None = None
        for idx, resp_format in enumerate(attempts):
            payload = dict(base_payload)
            if resp_format is not None:
                payload["response_format"] = resp_format
            try:
                resp = http.post(url, json=payload, headers=headers)
                if resp.status_code in (400, 422) and idx < len(attempts) - 1:
                    last_exc = httpx.HTTPStatusError(
                        f"HTTP {resp.status_code}: {resp.text[:300]}",
                        request=resp.request,
                        response=resp,
                    )
                    continue
                resp.raise_for_status()
                body = resp.json()
                break
            except httpx.HTTPError as exc:
                last_exc = exc
                raise LLMError(f"Failed to call llama.cpp at {url}: {exc}") from exc

        if body is None:
            raise LLMError(f"Failed to call llama.cpp at {url}: {last_exc}")
    finally:
        if owns_client:
            http.close()

    raw_content = _extract_choice_content(body)
    if not raw_content.strip():
        raise LLMError("llama.cpp returned an empty response.")

    metadata = parse_llm_response(raw_content, cfg.categories)
    return metadata, raw_content


def check_llm_connection(
    host: str,
    port: int | None = None,
    *,
    api_key: str = "",
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Check if llama.cpp (llama-server) is reachable and list available models from /v1/models."""
    base_url = build_llm_base_url(host, port)
    try:
        models = fetch_llm_models(base_url, api_key=api_key, client=client, timeout=2.5)
        return {"ok": True, "base_url": base_url, "models": models, "error": ""}
    except Exception as exc:
        return {"ok": False, "base_url": base_url, "models": [], "error": str(exc)}
