"""Unit tests for the Ollama model adapter using a mock HTTP transport."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import json

import httpx

from puffin.models import DecodingOptions, ModelRequest, OllamaClient, parse_intent_with_model


def test_ollama_adapter_translates_options_and_parses_intent() -> None:
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "message": {
                    "content": json.dumps(
                        {
                            "vendor_query": "Alpha Components",
                            "incident_date": "2026-03-12",
                            "threshold_amount": "50000.00",
                            "currency": "USD",
                        }
                    )
                },
                "prompt_eval_count": 120,
                "eval_count": 32,
            },
        )

    client = OllamaClient(
        model="qwen2.5:1.5b-Instruct",
        transport=httpx.MockTransport(handler),
    )
    intent, resp = parse_intent_with_model(
        client,
        "Alpha Components failed its inspection on 12 March. Which open customer orders over USD 50,000 are potentially affected?",
    )

    assert captured["url"] == "http://localhost:11434/api/chat"
    assert captured["body"]["options"]["num_ctx"] == 2048
    assert captured["body"]["options"]["num_predict"] == 256
    assert intent.vendor_query == "Alpha Components"
    assert intent.incident_date == date(2026, 3, 12)
    assert intent.threshold_amount == Decimal("50000.00")
    assert intent.currency == "USD"
    assert resp.prompt_tokens == 120
    assert resp.output_tokens == 32
