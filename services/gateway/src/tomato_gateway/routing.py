"""Turns the requested `model` into an ordered list of candidate deployments."""

from collections.abc import Callable, Iterable, Mapping

import orjson

from tomato_common.projection import CatalogConfig, DeploymentConfig, RoutePolicy, RoutingStrategy
from tomato_gateway.errors import UnsupportedParameterError
from tomato_gateway.providers.registry import ADAPTER_TYPES
from tomato_gateway.schemas import ChatCompletionRequest

MODEL_ALIASES: dict[str, RoutingStrategy] = {
    "tomato-cheap": RoutingStrategy.CHEAPEST,
    "tomato-fast": RoutingStrategy.FASTEST,
    "tomato-best": RoutingStrategy.BEST_QUALITY,
}
CHARS_PER_TOKEN = 4
DEFAULT_EXPECTED_OUTPUT_TOKENS = 512
# Assumed time to first token for a deployment with no recent measurement, so that
# `fastest` still tries it now and then instead of starving it of the traffic that measures it.
TTFT_PRIOR_MS = 1_000.0


def estimate_prompt_tokens(request: ChatCompletionRequest) -> int:
    """Cheap length-based estimate; billing always uses provider-reported usage."""
    characters = 0
    for message in request.messages:
        if isinstance(message.content, str):
            characters += len(message.content)
        elif message.content:
            characters += sum(len(part.get("text", "")) for part in message.content)
    if request.tools:
        characters += sum(
            len(orjson.dumps(tool.function.parameters or {})) for tool in request.tools
        )
    return -(-characters // CHARS_PER_TOKEN)


def resolve_candidates(
    request: ChatCompletionRequest,
    catalog: CatalogConfig,
    policy: RoutePolicy,
    is_available: Callable[[DeploymentConfig], bool],
    ttft_ms: Mapping[str, float],
    preferred_provider: str | None = None,
) -> list[DeploymentConfig]:
    """Order in which deployments are tried for this request."""
    eligible = eligible_deployments(request, catalog, policy, is_available)
    return order_candidates(request, eligible, policy, ttft_ms, preferred_provider)


def eligible_deployments(
    request: ChatCompletionRequest,
    catalog: CatalogConfig,
    policy: RoutePolicy,
    is_available: Callable[[DeploymentConfig], bool],
) -> list[DeploymentConfig]:
    """Deployments that may serve this request, in no particular order.

    Raises UnsupportedParameterError when deployments could serve the request but none of
    their providers can honour its output-shaping fields.
    """
    allowed = set(policy.candidates)
    servable = [
        deployment
        for deployment in catalog.deployments
        if (not allowed or deployment.id in allowed)
        and is_available(deployment)
        and _supports(deployment, request)
    ]
    return _honouring_output_fields(servable, catalog, request)


def order_candidates(
    request: ChatCompletionRequest,
    eligible: Iterable[DeploymentConfig],
    policy: RoutePolicy,
    ttft_ms: Mapping[str, float],
    preferred_provider: str | None = None,
) -> list[DeploymentConfig]:
    """A known model name comes first, then same-tier deployments, then the other tiers, each
    group ranked by the alias or route strategy; `strict_model` keeps only the named model.
    Unknown names, including "auto", are ranked by the route strategy,
    after the preferred provider's best-ranked model."""
    strategy = MODEL_ALIASES.get(request.model, policy.strategy)
    ranked = _rank(eligible, strategy, request, ttft_ms)
    requested = [d for d in ranked if request.model in (d.model_id, d.id)]
    if not requested:
        if request.model in MODEL_ALIASES:
            return ranked
        # Only its best model moves up: when that fails, the next one is another provider's if
        # the strategy ranks it higher.
        first = next((d for d in ranked if d.provider == preferred_provider), None)
        return ranked if first is None else [first, *(d for d in ranked if d is not first)]
    if policy.strict_model:
        return requested
    requested_ids = {d.id for d in requested}
    requested_tiers = {d.tier for d in requested}
    others = [d for d in ranked if d.id not in requested_ids]
    # Stable sort: keeps the strategy order inside the same-tier and other-tier groups.
    return requested + sorted(others, key=lambda d: d.tier not in requested_tiers)


def _honouring_output_fields(
    deployments: list[DeploymentConfig], catalog: CatalogConfig, request: ChatCompletionRequest
) -> list[DeploymentConfig]:
    fields = request.output_shaping_fields
    if not fields:
        return deployments
    adapters = {provider.name: ADAPTER_TYPES[provider.adapter] for provider in catalog.providers}
    eligible = [d for d in deployments if not fields & adapters[d.provider].unsupported_fields]
    if deployments and not eligible:
        names = sorted(
            set().union(*(fields & adapters[d.provider].unsupported_fields for d in deployments))
        )
        raise UnsupportedParameterError(
            f"{', '.join(names)} is not supported by any model that can serve this request.",
            param=names[0],
        )
    return eligible


def _supports(deployment: DeploymentConfig, request: ChatCompletionRequest) -> bool:
    if request.tools and not deployment.supports_tools:
        return False
    return deployment.supports_vision or not request.has_images


def _rank(
    deployments: Iterable[DeploymentConfig],
    strategy: RoutingStrategy,
    request: ChatCompletionRequest,
    ttft_ms: Mapping[str, float],
) -> list[DeploymentConfig]:
    """Sort by the strategy; ties fall to the next criterion and finally the id (deterministic)."""
    prompt_tokens = estimate_prompt_tokens(request)
    output_tokens = request.output_token_limit or DEFAULT_EXPECTED_OUTPUT_TOKENS

    def cost(deployment: DeploymentConfig) -> int:
        return deployment.prices.cost_micro_inr(prompt_tokens, output_tokens)

    def speed(deployment: DeploymentConfig) -> float:
        return ttft_ms.get(deployment.id, TTFT_PRIOR_MS)

    match strategy:
        case RoutingStrategy.CHEAPEST:
            return sorted(deployments, key=lambda d: (cost(d), speed(d), d.id))
        case RoutingStrategy.FASTEST:
            return sorted(deployments, key=lambda d: (speed(d), cost(d), d.id))
        case RoutingStrategy.BEST_QUALITY:
            return sorted(deployments, key=lambda d: (-d.quality_score, cost(d), d.id))
