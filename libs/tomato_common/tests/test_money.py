from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tomato_common.money import (
    TOKENS_PER_PRICE_UNIT,
    TokenPrices,
    format_inr,
    inr_to_micro_inr,
    usd_per_mtok_to_micro_inr_per_mtok,
)

token_counts = st.integers(min_value=0, max_value=2_000_000)
prices_per_mtok = st.integers(min_value=0, max_value=10_000_000_000)


@pytest.mark.parametrize(
    ("amount_inr", "expected"),
    [
        (Decimal("0"), 0),
        (Decimal("1"), 1_000_000),
        (Decimal("0.0000005"), 1),
        (Decimal("0.0000004"), 0),
        (Decimal("12.345678"), 12_345_678),
    ],
)
def test_inr_to_micro_inr_rounds_half_up(amount_inr: Decimal, expected: int) -> None:
    assert inr_to_micro_inr(amount_inr) == expected


def test_usd_price_converts_with_fx_rate() -> None:
    assert usd_per_mtok_to_micro_inr_per_mtok(Decimal("0.40"), Decimal("85.50")) == 34_200_000


def test_cost_uses_cached_price_for_cached_tokens_only() -> None:
    prices = TokenPrices(input=1_000_000, output=4_000_000, cached_input=250_000)

    cost = prices.cost_micro_inr(prompt_tokens=1_000, completion_tokens=500, cached_tokens=400)

    # 600 uncached * 1.0 + 400 cached * 0.25 + 500 output * 4.0 (micro-INR per token)
    assert cost == 600 + 100 + 2_000


def test_cost_rounds_up_fractional_micro_inr() -> None:
    prices = TokenPrices(input=1, output=1, cached_input=1)

    assert prices.cost_micro_inr(prompt_tokens=1, completion_tokens=0) == 1


def test_cost_of_zero_tokens_is_zero() -> None:
    prices = TokenPrices(input=34_200_000, output=136_800_000, cached_input=8_550_000)

    assert prices.cost_micro_inr(prompt_tokens=0, completion_tokens=0) == 0


def test_cached_tokens_above_prompt_tokens_never_produce_negative_cost() -> None:
    prices = TokenPrices(input=1_000_000, output=1_000_000, cached_input=0)

    assert prices.cost_micro_inr(prompt_tokens=10, completion_tokens=0, cached_tokens=50) == 0


def test_negative_prices_are_rejected() -> None:
    with pytest.raises(ValueError, match="greater than or equal to 0"):
        TokenPrices(input=-1, output=0, cached_input=0)


def test_cache_write_price_defaults_to_the_input_price() -> None:
    assert TokenPrices(input=7, output=9, cached_input=1).cache_write == 7


def test_cache_writes_are_billed_at_the_cache_write_price() -> None:
    prices = TokenPrices(
        input=1_000_000, output=4_000_000, cached_input=100_000, cache_write=1_250_000
    )

    cost = prices.cost_micro_inr(
        prompt_tokens=1_000, completion_tokens=100, cached_tokens=200, cache_write_tokens=400
    )

    # 400 plain input * 1.0 + 200 cache reads * 0.1 + 400 cache writes * 1.25 + 100 output * 4.0
    assert cost == 400 + 20 + 500 + 400


@given(
    prompt=token_counts,
    completion=token_counts,
    cached=token_counts,
    written=token_counts,
    input_price=prices_per_mtok,
    output_price=prices_per_mtok,
    cached_price=prices_per_mtok,
    write_price=prices_per_mtok,
)
def test_cost_is_the_exact_ceiling_of_usage_times_prices(
    prompt: int,
    completion: int,
    cached: int,
    written: int,
    input_price: int,
    output_price: int,
    cached_price: int,
    write_price: int,
) -> None:
    cached = min(cached, prompt)
    written = min(written, prompt - cached)
    prices = TokenPrices(
        input=input_price, output=output_price, cached_input=cached_price, cache_write=write_price
    )

    cost = prices.cost_micro_inr(prompt, completion, cached, written)

    exact = (
        Decimal((prompt - cached - written) * input_price)
        + cached * cached_price
        + written * write_price
        + completion * output_price
    ) / TOKENS_PER_PRICE_UNIT
    assert cost - 1 < exact <= cost


@pytest.mark.parametrize(
    ("amount_micro_inr", "expected"),
    [
        (0, "₹0.00"),
        (5_000_000, "₹5.00"),
        (5_500_000, "₹5.50"),
        (1_234_567, "₹1.234567"),
        (2_000, "₹0.002"),
        (30, "₹0.00003"),
        (1, "₹0.000001"),
        (123_456_789_000, "₹123,456.789"),
    ],
)
def test_format_inr_shows_the_exact_amount_with_at_least_paise(
    amount_micro_inr: int, expected: str
) -> None:
    assert format_inr(amount_micro_inr) == expected
