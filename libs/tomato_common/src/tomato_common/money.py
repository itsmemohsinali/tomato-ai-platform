"""Integer money arithmetic in micro-rupees (1 INR = 1,000,000 micro-INR)."""

from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

MICRO_INR_PER_INR = 1_000_000
TOKENS_PER_PRICE_UNIT = 1_000_000


def inr_to_micro_inr(amount_inr: Decimal) -> int:
    return int((amount_inr * MICRO_INR_PER_INR).to_integral_value(rounding=ROUND_HALF_UP))


def format_inr(amount_micro_inr: int) -> str:
    """Exact rupees, at least two decimals: 5_000_000 -> '₹5.00', 2_000 -> '₹0.002'.

    Display only, never for arithmetic. Not rounded to paise: a budget below one paisa would
    otherwise read as '₹0.00'.
    """
    rupees, micro_inr = divmod(amount_micro_inr, MICRO_INR_PER_INR)
    fraction = f"{micro_inr:06d}".rstrip("0").ljust(2, "0")
    return f"₹{rupees:,}.{fraction}"


def usd_per_mtok_to_micro_inr_per_mtok(price_usd: Decimal, usd_inr_rate: Decimal) -> int:
    return inr_to_micro_inr(price_usd * usd_inr_rate)


class TokenPrices(BaseModel):
    """Prices of one deployment in micro-INR per million tokens."""

    model_config = ConfigDict(frozen=True)

    input: int = Field(ge=0)
    output: int = Field(ge=0)
    cached_input: int = Field(ge=0)
    # Writing a prompt into the provider's cache (Anthropic bills it above the input price).
    cache_write: int = Field(ge=0)

    @model_validator(mode="before")
    @classmethod
    def _cache_write_defaults_to_input(cls, data: Any) -> Any:
        if isinstance(data, dict) and data.get("cache_write") is None:
            return {**data, "cache_write": data.get("input")}
        return data

    def cost_micro_inr(
        self,
        prompt_tokens: int,
        completion_tokens: int,
        cached_tokens: int = 0,
        cache_write_tokens: int = 0,
    ) -> int:
        """`prompt_tokens` is the OpenAI-style total and already includes cache reads and
        writes; each part is priced at its own rate and the sum is rounded up once."""
        uncached_tokens = max(prompt_tokens - cached_tokens - cache_write_tokens, 0)
        scaled_total = (
            uncached_tokens * self.input
            + cached_tokens * self.cached_input
            + cache_write_tokens * self.cache_write
            + completion_tokens * self.output
        )
        # Ceiling division: a call is never billed less than it cost.
        return -(-scaled_total // TOKENS_PER_PRICE_UNIT)
