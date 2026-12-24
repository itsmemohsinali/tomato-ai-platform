"""What a request may cost before it runs, and what it did cost after.

Billing always uses the provider's reported usage. Estimates exist only to reserve budget up
front, and to charge for a stream that ended without a final usage report.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from tomato_common.projection import DeploymentConfig, RoutePolicy
from tomato_gateway.routing import CHARS_PER_TOKEN, estimate_prompt_tokens
from tomato_gateway.schemas import ChatCompletionRequest, TokenUsage


@dataclass(frozen=True, slots=True)
class Estimate:
    cost_micro_inr: int
    tokens: int

    def times(self, calls: int) -> "Estimate":
        """The estimate for a request that may make this many provider calls."""
        return Estimate(self.cost_micro_inr * calls, self.tokens * calls)


@dataclass(frozen=True, slots=True)
class MeteredUsage:
    usage: TokenUsage
    cost_micro_inr: int
    # True when the provider never reported usage and the tokens were estimated.
    is_estimated: bool


def combine_metered(parts: Sequence[MeteredUsage]) -> MeteredUsage | None:
    """One request's usage over all its billed provider calls (a repair is a second call)."""
    if not parts:
        return None
    if len(parts) == 1:
        return parts[0]
    return MeteredUsage(
        sum_usage(part.usage for part in parts),
        sum(part.cost_micro_inr for part in parts),
        any(part.is_estimated for part in parts),
    )


def sum_usage(usages: Iterable[TokenUsage]) -> TokenUsage:
    collected = list(usages)
    return TokenUsage(
        prompt_tokens=sum(usage.prompt_tokens for usage in collected),
        completion_tokens=sum(usage.completion_tokens for usage in collected),
        cached_tokens=sum(usage.cached_tokens for usage in collected),
        cache_write_tokens=sum(usage.cache_write_tokens for usage in collected),
    )


def cap_output_tokens(request: ChatCompletionRequest, policy: RoutePolicy) -> ChatCompletionRequest:
    """Apply the route's output cap; a request asking for more is lowered to it."""
    cap = policy.max_output_tokens
    if cap is None:
        return request
    requested = request.output_token_limit
    if requested is not None and requested <= cap:
        return request
    field = "max_completion_tokens" if request.max_completion_tokens else "max_tokens"
    return request.model_copy(update={field: cap})


def estimate_request(
    request: ChatCompletionRequest, candidates: Iterable[DeploymentConfig]
) -> Estimate:
    """The most this request can cost on any of its candidates.

    Reserving the maximum means a fallback to a pricier deployment is still covered. The
    prompt is estimated from its length; the output from the request's cap, or else the
    deployment's maximum output.
    """
    prompt_tokens = estimate_prompt_tokens(request)
    cost = tokens = 0
    for deployment in candidates:
        output_tokens = min(
            request.output_token_limit or deployment.max_output_tokens,
            deployment.max_output_tokens,
        )
        cost = max(cost, deployment.prices.cost_micro_inr(prompt_tokens, output_tokens))
        tokens = max(tokens, prompt_tokens + output_tokens)
    return Estimate(cost, tokens)


class UsageMeter:
    """Follows the response of the deployment that served a request.

    Counts the characters relayed to the client, so that a stream which ends without the
    provider's final usage (interrupted, or abandoned by the client) can still be charged.
    """

    def __init__(self, deployment: DeploymentConfig, request: ChatCompletionRequest) -> None:
        self._deployment = deployment
        self._estimated_prompt_tokens = estimate_prompt_tokens(request)
        self._reported: TokenUsage | None = None
        self._relayed_characters = 0

    def record_usage(self, usage: TokenUsage | None) -> None:
        if usage is not None:
            self._reported = usage

    def record_chunk(self, chunk: dict[str, Any]) -> None:
        for choice in chunk.get("choices") or ():
            delta = choice.get("delta") or {}
            self._relayed_characters += len(delta.get("content") or "")
            for tool_call in delta.get("tool_calls") or ():
                self._relayed_characters += len(
                    (tool_call.get("function") or {}).get("arguments") or ""
                )

    def result(self) -> MeteredUsage:
        if self._reported is not None:
            usage, is_estimated = self._reported, False
        else:
            usage = TokenUsage(
                prompt_tokens=self._estimated_prompt_tokens,
                completion_tokens=-(-self._relayed_characters // CHARS_PER_TOKEN),
            )
            is_estimated = True
        cost = self._deployment.prices.cost_micro_inr(
            usage.prompt_tokens,
            usage.completion_tokens,
            usage.cached_tokens,
            usage.cache_write_tokens,
        )
        return MeteredUsage(usage, cost, is_estimated)
