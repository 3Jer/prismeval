from __future__ import annotations

from decimal import Decimal

import pytest

from prismeval.config import get_settings
from prismeval.tracer.pricing import estimate_cost_usd, parse_pricing_overrides


@pytest.mark.parametrize(
    "model, expected",
    [
        ("claude-sonnet-4-6", "3"),
        ("Anthropic/CLAUDE-sonnet-4-5-20250929", "3"),
        ("openai/gpt-4o-mini-2024-07-18", "0.15"),
        ("gpt-4o", "2.50"),
        ("deepseek/deepseek-chat", "0.27"),
        ("deepseek/deepseek-flash", "0.15"),
        ("deepseek-v4-pro", "0.55"),
        ("qwen3-coder-plus", "0.30"),
    ],
)
def test_model_prefixes(model: str, expected: str) -> None:
    assert estimate_cost_usd(model, input_tokens=1_000_000, output_tokens=0) == Decimal(expected)


def test_cache_billing_and_quantization() -> None:
    assert estimate_cost_usd("unknown", input_tokens=10, output_tokens=0) is None
    assert estimate_cost_usd(
        "claude-sonnet-4",
        input_tokens=1000,
        output_tokens=100,
        cache_read_tokens=400,
        cache_write_tokens=200,
    ) == Decimal("0.003570")
    assert estimate_cost_usd(
        "claude-sonnet-4",
        input_tokens=1,
        output_tokens=0,
        cache_read_tokens=400,
        cache_write_tokens=200,
    ) == Decimal("0.000870")
    assert estimate_cost_usd(
        "gpt-4o-mini", input_tokens=10, output_tokens=0, cache_write_tokens=10
    ) == Decimal("0.000002")


def test_custom_pricing(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setenv(
        "PRISMEVAL_MODEL_PRICING_JSON",
        '{"OPENAI/gpt-4o":{"input":4,"output":5},'
        '"my-model":{"input":1,"output":4,"cache_read":0,"cache_write":1.25}}',
    )
    get_settings.cache_clear()
    try:
        assert estimate_cost_usd("gpt-4o", input_tokens=1000, output_tokens=10) == Decimal(
            "0.00405"
        )
        assert estimate_cost_usd(
            "my-model-v1",
            input_tokens=100,
            output_tokens=20,
            cache_read_tokens=60,
            cache_write_tokens=40,
        ) == Decimal("0.000130")
        monkeypatch.setenv("PRISMEVAL_MODEL_PRICING_JSON", "{invalid")
        get_settings.cache_clear()
        assert estimate_cost_usd("gpt-4o", input_tokens=1000, output_tokens=0) == Decimal("0.0025")
        assert "PRISMEVAL_MODEL_PRICING_JSON" in caplog.text
        assert "{invalid" not in caplog.text
    finally:
        get_settings.cache_clear()


@pytest.mark.parametrize("raw", ["[]", '{"a":{}}', '{"a":{"input":-1,"output":0}}'])
def test_invalid_prices(raw: str) -> None:
    assert parse_pricing_overrides(raw) == {}
