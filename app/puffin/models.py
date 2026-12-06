"""Backend-agnostic local model interface and Ollama adapter."""

from __future__ import annotations

import json
import time
from typing import Any, Protocol

import httpx
from pydantic import BaseModel, Field

from puffin.domain import InvestigationIntent


class DecodingOptions(BaseModel):
    """Decoding and budget controls (defaults match Plan.md Step 1 limits)."""

    temperature: float = 0.0
    top_k: int | None = None
    top_p: float | None = None
    seed: int | None = 42
    context_tokens: int = 2048
    max_output_tokens: int = 256


class ModelRequest(BaseModel):
    task_name: str
    system_prompt: str
    user_prompt: str
    decoding: DecodingOptions = Field(default_factory=DecodingOptions)
    deadline_seconds: float = 30.0
    json_schema: dict[str, Any] | None = None


class ModelResponse(BaseModel):
    backend: str
    model: str
    text: str
    prompt_tokens: int | None = None
    output_tokens: int | None = None
    elapsed_ms: float
    effective_options: dict[str, Any]


class ModelClient(Protocol):
    """Single inference interface shared across Ollama (now) and vLLM (Step 5)."""

    def generate(self, request: ModelRequest) -> ModelResponse: ...


class OllamaClient:
    """Ollama chat adapter translating Puffin options to Ollama's /api/chat."""

    def __init__(
        self,
        model: str = "qwen2.5:1.5b-Instruct",
        base_url: str = "http://localhost:11434",
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.model = model
        self.base_url = base_url.rstrip("/")
        self._transport = transport

    def build_payload(self, request: ModelRequest) -> tuple[dict[str, Any], dict[str, Any]]:
        # Translate Puffin's generic DecodingOptions into Ollama's specific option names.
        d = request.decoding
        options: dict[str, Any] = {
            "num_ctx": d.context_tokens,       # Total prompt + output context window
            "num_predict": d.max_output_tokens, # Max tokens the model may generate
            "temperature": d.temperature,
        }
        if d.top_k is not None:
            options["top_k"] = d.top_k
        if d.top_p is not None:
            options["top_p"] = d.top_p
        if d.seed is not None:
            options["seed"] = d.seed

        payload: dict[str, Any] = {
            "model": self.model,
            "stream": False,
            "messages": [
                {"role": "system", "content": request.system_prompt},
                {"role": "user", "content": request.user_prompt},
            ],
            "options": options,
        }
        # Passing a JSON Schema forces Ollama to constrain output to valid matching JSON.
        if request.json_schema is not None:
            payload["format"] = request.json_schema
        return payload, options

    def generate(self, request: ModelRequest) -> ModelResponse:
        payload, options = self.build_payload(request)
        t0 = time.perf_counter()
        with httpx.Client(timeout=request.deadline_seconds, transport=self._transport) as client:
            resp = client.post(f"{self.base_url}/api/chat", json=payload)
            resp.raise_for_status()
            data = resp.json()
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        content = data.get("message", {}).get("content", "")
        return ModelResponse(
            backend="ollama",
            model=self.model,
            text=content,
            prompt_tokens=data.get("prompt_eval_count"),
            output_tokens=data.get("eval_count"),
            elapsed_ms=round(elapsed_ms, 2),
            effective_options=options,
        )


def parse_intent_with_model(
    client: ModelClient,
    question: str,
    *,
    default_year: int = 2026,
) -> tuple[InvestigationIntent, ModelResponse]:
    """Use the local model to propose a strictly validated InvestigationIntent."""
    system_prompt = (
        "Extract ONLY these four JSON fields from the user's question:\n"
        '- vendor_query: ONLY the supplier/vendor name or ID (e.g. "Alpha Components"), never the full sentence.\n'
        f"- incident_date: date in YYYY-MM-DD format (if year is omitted, use {default_year}).\n"
        '- threshold_amount: numeric threshold as a decimal string (e.g. "50000.00").\n'
        '- currency: 3-letter currency code (e.g. "USD").'
    )
    req = ModelRequest(
        task_name="parse_investigation_intent",
        system_prompt=system_prompt,
        user_prompt=question,
        decoding=DecodingOptions(temperature=0.0, context_tokens=2048, max_output_tokens=256),
        json_schema=InvestigationIntent.model_json_schema(),
    )
    resp = client.generate(req)
    # Pydantic validates every field type (date, Decimal, required strings) before returning.
    intent = InvestigationIntent.model_validate(json.loads(resp.text))
    return intent, resp
