from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, getcontext
from functools import lru_cache
from typing import Any

from prismeval.config import get_settings

logger = logging.getLogger(__name__)

_COST_UNIT = Decimal("0.000001")
_MAX_COST = Decimal("999999.999999")


def normalize_cost(value: Any) -> Decimal:
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return Decimal(0).quantize(_COST_UNIT)
    if not amount.is_finite():
        return Decimal(0).quantize(_COST_UNIT)
    return min(_MAX_COST, max(Decimal(0), amount)).quantize(_COST_UNIT)


@dataclass(frozen=True, slots=True)
class ModelPrice:
    """USD per 1,000,000 tokens."""

    input_per_mtok: Decimal
    output_per_mtok: Decimal
    cache_read_per_mtok: Decimal | None = None
    cache_write_per_mtok: Decimal | None = None


_SONNET = ModelPrice(Decimal("3"), Decimal("15"), Decimal("0.30"), Decimal("3.75"))
DEFAULT_MODEL_PRICING: dict[str, ModelPrice] = {
    "claude-sonnet-4-6": _SONNET,
    "claude-sonnet-4-5": _SONNET,
    "claude-sonnet-4": _SONNET,
    "claude-opus-4": ModelPrice(Decimal("15"), Decimal("75"), Decimal("1.50"), Decimal("18.75")),
    "claude-haiku-4-5": ModelPrice(Decimal("1"), Decimal("5"), Decimal("0.10"), Decimal("1.25")),
    "claude-3-5-sonnet": _SONNET,
    "claude-3-5-haiku": ModelPrice(Decimal("0.8"), Decimal("4"), Decimal("0.08"), Decimal("1")),
    "gpt-4o-mini": ModelPrice(Decimal("0.15"), Decimal("0.60"), Decimal("0.075")),
    "gpt-4o": ModelPrice(Decimal("2.50"), Decimal("10"), Decimal("1.25")),
    "gpt-4.1-mini": ModelPrice(Decimal("0.40"), Decimal("1.60"), Decimal("0.10")),
    "gpt-4.1": ModelPrice(Decimal("2"), Decimal("8"), Decimal("0.50")),
    "o3-mini": ModelPrice(Decimal("1.10"), Decimal("4.40"), Decimal("0.55")),
    "deepseek-chat": ModelPrice(Decimal("0.27"), Decimal("1.10"), Decimal("0.07")),
    "deepseek-reasoner": ModelPrice(Decimal("0.55"), Decimal("2.19"), Decimal("0.14")),
    "deepseek-flash": ModelPrice(Decimal("0.15"), Decimal("0.60"), Decimal("0.005")),
    "deepseek-v4-pro": ModelPrice(Decimal("0.55"), Decimal("2.20"), Decimal("0.05")),
    "qwen3-coder": ModelPrice(Decimal("0.30"), Decimal("1.20"), Decimal("0.06")),
}


def _model_key(model: str) -> str:
    provider, sep, name = model.strip().lower().partition("/")
    if sep and provider in {"anthropic", "openai", "deepseek", "qwen", "dashscope"}:
        return name
    return provider + sep + name


def _rate(value: Any) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (Decimal, int, str)):
        raise ValueError
    rate = Decimal(value)
    # Leave room for multiplication by 32-bit token counts and summation.
    if not rate.is_finite() or rate < 0 or rate.adjusted() + 10 > getcontext().Emax:
        raise ValueError
    return rate


def parse_pricing_overrides(raw_json: str | None) -> dict[str, ModelPrice]:
    if not raw_json:
        return {}
    try:
        data = json.loads(raw_json, parse_float=Decimal)
        if not isinstance(data, dict):
            raise ValueError
        overrides = {}
        for name, rates in data.items():
            key = _model_key(name)
            if not key or not isinstance(rates, dict):
                raise ValueError
            overrides[key] = ModelPrice(
                _rate(rates["input"]),
                _rate(rates["output"]),
                _rate(rates["cache_read"]) if rates.get("cache_read") is not None else None,
                _rate(rates["cache_write"]) if rates.get("cache_write") is not None else None,
            )
        return overrides
    except (ValueError, KeyError, InvalidOperation, RecursionError):
        logger.warning("Invalid PRISMEVAL_MODEL_PRICING_JSON, using default prices")
        return {}


@lru_cache(maxsize=1)
def _prices(raw_json: str | None) -> dict[str, ModelPrice]:
    return DEFAULT_MODEL_PRICING | parse_pricing_overrides(raw_json)


def estimate_cost_usd(
    model: str | None,
    *,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
) -> Decimal | None:
    if not model:
        return None
    prices = _prices(get_settings().model_pricing_json)
    name = _model_key(model)
    prefix = max((key for key in prices if name.startswith(key)), key=len, default=None)
    if prefix is None:
        return None
    price = prices[prefix]
    read = price.cache_read_per_mtok
    write = price.cache_write_per_mtok
    non_cached_input = max(0, input_tokens - cache_read_tokens - cache_write_tokens)
    total = (
        non_cached_input * price.input_per_mtok
        + cache_read_tokens * (read if read is not None else price.input_per_mtok)
        + cache_write_tokens * (write if write is not None else price.input_per_mtok)
        + output_tokens * price.output_per_mtok
    )
    return normalize_cost(total / Decimal(1_000_000))
