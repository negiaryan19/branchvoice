"""Fail-closed model pricing and worst-case budget reservation math.

Model spend is always tracked separately from infrastructure cost.
Unknown models or missing prices raise PricingError and block execution before
any provider call is dispatched.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_UP

USD_TO_INR_REFERENCE = Decimal("85.00")


class PricingError(ValueError):
    """Raised when a model lacks a verified price entry or cap is invalid."""


@dataclass(frozen=True)
class ModelPrice:
    input_per_million_usd: Decimal
    output_per_million_usd: Decimal
    label: str


# Conservative published reference rates (USD per 1M tokens). Override via explicit
# config if provider rates change; unknown models ALWAYS fail closed.
MODEL_PRICES: dict[str, ModelPrice] = {
    "offline-rules": ModelPrice(Decimal("0"), Decimal("0"), "Local rules (no API cost)"),
    "claude-haiku-4-5": ModelPrice(Decimal("1.00"), Decimal("5.00"), "Anthropic Claude Haiku 4.5"),
    "claude-sonnet-4-5": ModelPrice(Decimal("3.00"), Decimal("15.00"), "Anthropic Claude Sonnet 4.5"),
}


def price_for(model: str) -> ModelPrice:
    entry = MODEL_PRICES.get(model)
    if entry is None:
        raise PricingError(f"Unknown model pricing for {model!r}; refusing to run unpriced call.")
    return entry


def estimate_worst_case_usd(model: str, max_input_tokens: int, max_output_tokens: int) -> Decimal:
    if max_input_tokens < 0 or max_output_tokens < 0:
        raise PricingError("Token bounds must be non-negative.")
    price = price_for(model)
    million = Decimal("1000000")
    cost = (
        (Decimal(max_input_tokens) * price.input_per_million_usd / million)
        + (Decimal(max_output_tokens) * price.output_per_million_usd / million)
    )
    return cost.quantize(Decimal("0.000001"), rounding=ROUND_UP)


def compute_actual_cost_usd(model: str, input_tokens: int, output_tokens: int) -> Decimal:
    if input_tokens < 0 or output_tokens < 0:
        raise PricingError("Token counts must be non-negative.")
    price = price_for(model)
    million = Decimal("1000000")
    cost = (
        (Decimal(input_tokens) * price.input_per_million_usd / million)
        + (Decimal(output_tokens) * price.output_per_million_usd / million)
    )
    return cost.quantize(Decimal("0.000001"), rounding=ROUND_UP)


def usd_to_inr(amount_usd: Decimal) -> Decimal:
    return (amount_usd * USD_TO_INR_REFERENCE).quantize(Decimal("0.01"), rounding=ROUND_UP)
