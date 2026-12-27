from collections.abc import Callable

import pytest

from tomato_common.money import TokenPrices
from tomato_common.projection import (
    CatalogConfig,
    DeploymentConfig,
    ProviderConfig,
    RoutePolicy,
    RoutingStrategy,
)
from tomato_gateway.errors import UnsupportedParameterError
from tomato_gateway.routing import TTFT_PRIOR_MS, estimate_prompt_tokens, resolve_candidates
from tomato_gateway.schemas import ChatCompletionRequest

DeploymentFactory = Callable[..., DeploymentConfig]
RequestFactory = Callable[..., ChatCompletionRequest]

POLICY = RoutePolicy()
NO_TTFT: dict[str, float] = {}


@pytest.fixture
def catalog(make_deployment: DeploymentFactory) -> CatalogConfig:
    return CatalogConfig(
        version=1,
        providers=(
            ProviderConfig(name="a", adapter="openai_compatible", base_url="https://a"),
            ProviderConfig(name="b", adapter="openai_compatible", base_url="https://b"),
            ProviderConfig(name="c", adapter="anthropic", base_url="https://c"),
        ),
        deployments=(
            make_deployment(
                id="b/mid",
                provider="b",
                model_id="mid",
                supports_tools=False,
                prices=TokenPrices(input=50, output=50, cached_input=5),
                quality_score=0.6,
            ),
            make_deployment(
                id="a/cheap",
                provider="a",
                model_id="cheap",
                prices=TokenPrices(input=10, output=10, cached_input=1),
                quality_score=0.5,
            ),
            make_deployment(
                id="c/best",
                provider="c",
                model_id="best",
                supports_vision=False,
                prices=TokenPrices(input=900, output=900, cached_input=90),
                quality_score=0.95,
            ),
        ),
    )


def _ids(deployments: list[DeploymentConfig]) -> list[str]:
    return [deployment.id for deployment in deployments]


def _all_available(_: DeploymentConfig) -> bool:
    return True


def test_auto_routes_by_team_strategy_cheapest_first(
    catalog: CatalogConfig, make_request: RequestFactory
) -> None:
    candidates = resolve_candidates(
        make_request(model="auto"), catalog, POLICY, _all_available, NO_TTFT
    )

    assert _ids(candidates) == ["a/cheap", "b/mid", "c/best"]


def test_unknown_model_name_routes_like_auto(
    catalog: CatalogConfig, make_request: RequestFactory
) -> None:
    candidates = resolve_candidates(
        make_request(model="gpt-99"), catalog, POLICY, _all_available, NO_TTFT
    )

    assert _ids(candidates) == ["a/cheap", "b/mid", "c/best"]


def test_best_alias_ranks_by_quality(catalog: CatalogConfig, make_request: RequestFactory) -> None:
    candidates = resolve_candidates(
        make_request(model="tomato-best"), catalog, POLICY, _all_available, NO_TTFT
    )

    assert _ids(candidates) == ["c/best", "b/mid", "a/cheap"]


@pytest.mark.parametrize("requested", ["best", "c/best"])
def test_known_model_is_tried_first_then_rest_by_strategy(
    catalog: CatalogConfig, make_request: RequestFactory, requested: str
) -> None:
    candidates = resolve_candidates(
        make_request(model=requested), catalog, POLICY, _all_available, NO_TTFT
    )

    assert _ids(candidates) == ["c/best", "a/cheap", "b/mid"]


def test_tool_requests_skip_deployments_without_tool_support(
    catalog: CatalogConfig, make_request: RequestFactory
) -> None:
    request = make_request(
        tools=[{"type": "function", "function": {"name": "get_order", "parameters": {}}}]
    )

    candidates = resolve_candidates(request, catalog, POLICY, _all_available, NO_TTFT)

    assert "b/mid" not in _ids(candidates)


def test_image_requests_skip_deployments_without_vision(
    catalog: CatalogConfig, make_request: RequestFactory
) -> None:
    request = make_request(
        messages=[
            {
                "role": "user",
                "content": [{"type": "image_url", "image_url": {"url": "https://x/y.png"}}],
            }
        ]
    )

    candidates = resolve_candidates(request, catalog, POLICY, _all_available, NO_TTFT)

    assert "c/best" not in _ids(candidates)


def test_unavailable_providers_are_excluded(
    catalog: CatalogConfig, make_request: RequestFactory
) -> None:
    candidates = resolve_candidates(
        make_request(), catalog, POLICY, lambda deployment: deployment.provider != "a", NO_TTFT
    )

    assert _ids(candidates) == ["b/mid", "c/best"]


def test_no_eligible_deployment_returns_empty_list(
    catalog: CatalogConfig, make_request: RequestFactory
) -> None:
    assert resolve_candidates(make_request(), catalog, POLICY, lambda _: False, NO_TTFT) == []


def test_prompt_token_estimate_rounds_up_characters_over_four(
    make_request: RequestFactory,
) -> None:
    request = make_request(
        messages=[
            {"role": "user", "content": "12345"},
            {"role": "user", "content": [{"type": "text", "text": "abc"}]},
        ]
    )

    assert estimate_prompt_tokens(request) == 2


@pytest.mark.parametrize(
    "fields",
    [
        {"logprobs": True},
        {"top_logprobs": 3},
        {"logit_bias": {"50256": -100}},
    ],
)
def test_output_shaping_fields_skip_providers_that_cannot_honour_them(
    catalog: CatalogConfig, make_request: RequestFactory, fields: dict[str, object]
) -> None:
    request = make_request(model="tomato-best", **fields)

    candidates = resolve_candidates(request, catalog, POLICY, _all_available, NO_TTFT)

    assert "c/best" not in _ids(candidates)
    assert candidates


@pytest.mark.parametrize(
    "fields",
    [
        {"logprobs": False},
        {"top_logprobs": 0},
        {"response_format": {"type": "text"}},
        {"modalities": ["text"]},
        {"seed": 7, "presence_penalty": 0.5},
    ],
)
def test_fields_without_effect_on_the_answer_shape_do_not_restrict_routing(
    catalog: CatalogConfig, make_request: RequestFactory, fields: dict[str, object]
) -> None:
    request = make_request(model="tomato-best", **fields)

    assert (
        _ids(resolve_candidates(request, catalog, POLICY, _all_available, NO_TTFT))[0] == "c/best"
    )


@pytest.mark.parametrize(
    "response_format",
    [
        {"type": "json_object"},
        {"type": "json_schema", "json_schema": {"name": "x", "schema": {"type": "object"}}},
    ],
)
def test_json_output_can_be_served_by_every_provider(
    catalog: CatalogConfig, make_request: RequestFactory, response_format: dict[str, object]
) -> None:
    request = make_request(model="tomato-best", response_format=response_format)

    candidates = resolve_candidates(request, catalog, POLICY, _all_available, NO_TTFT)

    assert _ids(candidates)[0] == "c/best"


def test_output_shaping_field_no_servable_provider_supports_is_a_clear_400(
    catalog: CatalogConfig, make_request: RequestFactory
) -> None:
    request = make_request(logprobs=True, response_format={"type": "json_object"})

    def only_anthropic(deployment: DeploymentConfig) -> bool:
        return deployment.provider == "c"

    with pytest.raises(UnsupportedParameterError) as raised:
        resolve_candidates(request, catalog, POLICY, only_anthropic, NO_TTFT)

    assert raised.value.status_code == 400
    assert raised.value.param == "logprobs"
    assert raised.value.message.startswith("logprobs is not supported")


def test_no_available_provider_is_not_reported_as_unsupported_parameter(
    catalog: CatalogConfig, make_request: RequestFactory
) -> None:
    request = make_request(logprobs=True)

    assert resolve_candidates(request, catalog, POLICY, lambda _: False, NO_TTFT) == []


def test_fastest_ranks_by_measured_time_to_first_token(
    catalog: CatalogConfig, make_request: RequestFactory
) -> None:
    policy = RoutePolicy(strategy=RoutingStrategy.FASTEST)
    ttft = {"a/cheap": 900.0, "b/mid": 150.0, "c/best": 400.0}

    candidates = resolve_candidates(make_request(), catalog, policy, _all_available, ttft)

    assert _ids(candidates) == ["b/mid", "c/best", "a/cheap"]


def test_fastest_follows_changes_in_measurements(
    catalog: CatalogConfig, make_request: RequestFactory
) -> None:
    policy = RoutePolicy(strategy=RoutingStrategy.FASTEST)
    before = {"a/cheap": 100.0, "b/mid": 300.0, "c/best": 300.0}
    after = {**before, "a/cheap": 2_500.0}

    first = resolve_candidates(make_request(), catalog, policy, _all_available, before)
    second = resolve_candidates(make_request(), catalog, policy, _all_available, after)

    assert _ids(first)[0] == "a/cheap"
    assert _ids(second)[-1] == "a/cheap"


def test_unmeasured_deployment_is_ranked_with_the_prior(
    catalog: CatalogConfig, make_request: RequestFactory
) -> None:
    policy = RoutePolicy(strategy=RoutingStrategy.FASTEST)
    ttft = {"a/cheap": TTFT_PRIOR_MS + 1, "b/mid": TTFT_PRIOR_MS - 1}

    candidates = resolve_candidates(make_request(), catalog, policy, _all_available, ttft)

    assert _ids(candidates) == ["b/mid", "c/best", "a/cheap"]


def test_fast_alias_overrides_the_route_strategy(
    catalog: CatalogConfig, make_request: RequestFactory
) -> None:
    ttft = {"a/cheap": 900.0, "b/mid": 100.0, "c/best": 500.0}

    candidates = resolve_candidates(
        make_request(model="tomato-fast"), catalog, POLICY, _all_available, ttft
    )

    assert _ids(candidates)[0] == "b/mid"


def test_cheapest_ties_are_broken_by_speed_then_id(
    make_deployment: DeploymentFactory, make_request: RequestFactory
) -> None:
    same_price = TokenPrices(input=100, output=100, cached_input=10)
    catalog = CatalogConfig(
        version=1,
        providers=(ProviderConfig(name="a", adapter="openai_compatible", base_url="https://a"),),
        deployments=tuple(
            make_deployment(
                id=deployment_id, provider="a", model_id=deployment_id, prices=same_price
            )
            for deployment_id in ("a/z", "a/y", "a/x")
        ),
    )

    candidates = resolve_candidates(make_request(), catalog, POLICY, _all_available, {"a/z": 50.0})

    assert _ids(candidates) == ["a/z", "a/x", "a/y"]


def test_best_quality_ties_are_broken_by_cost(
    make_deployment: DeploymentFactory, make_request: RequestFactory
) -> None:
    catalog = CatalogConfig(
        version=1,
        providers=(ProviderConfig(name="a", adapter="openai_compatible", base_url="https://a"),),
        deployments=(
            make_deployment(
                id="a/pricey",
                provider="a",
                model_id="pricey",
                quality_score=0.9,
                prices=TokenPrices(input=900_000, output=900_000, cached_input=90_000),
            ),
            make_deployment(
                id="a/thrifty",
                provider="a",
                model_id="thrifty",
                quality_score=0.9,
                prices=TokenPrices(input=100_000, output=100_000, cached_input=10_000),
            ),
        ),
    )
    policy = RoutePolicy(strategy=RoutingStrategy.BEST_QUALITY)

    candidates = resolve_candidates(make_request(), catalog, policy, _all_available, NO_TTFT)

    assert _ids(candidates) == ["a/thrifty", "a/pricey"]


def test_route_allow_list_limits_candidates(
    catalog: CatalogConfig, make_request: RequestFactory
) -> None:
    policy = RoutePolicy(candidates=("c/best", "b/mid"))

    candidates = resolve_candidates(make_request(), catalog, policy, _all_available, NO_TTFT)

    assert _ids(candidates) == ["b/mid", "c/best"]


def test_known_model_falls_back_to_same_tier_before_other_tiers(
    make_deployment: DeploymentFactory, make_request: RequestFactory
) -> None:
    catalog = CatalogConfig(
        version=1,
        providers=(
            ProviderConfig(name="a", adapter="openai_compatible", base_url="https://a"),
            ProviderConfig(name="b", adapter="openai_compatible", base_url="https://b"),
        ),
        deployments=(
            make_deployment(
                id="a/small",
                provider="a",
                model_id="a-small",
                tier="small",
                prices=TokenPrices(input=1, output=1, cached_input=1),
            ),
            make_deployment(
                id="a/large",
                provider="a",
                model_id="a-large",
                tier="large",
                prices=TokenPrices(input=500, output=500, cached_input=50),
            ),
            make_deployment(
                id="b/large",
                provider="b",
                model_id="b-large",
                tier="large",
                prices=TokenPrices(input=900, output=900, cached_input=90),
            ),
        ),
    )

    candidates = resolve_candidates(
        make_request(model="a-large"), catalog, POLICY, _all_available, NO_TTFT
    )

    assert _ids(candidates) == ["a/large", "b/large", "a/small"]


def test_strict_model_keeps_only_the_named_model(
    catalog: CatalogConfig, make_request: RequestFactory
) -> None:
    candidates = resolve_candidates(
        make_request(model="best"),
        catalog,
        RoutePolicy(strict_model=True),
        _all_available,
        NO_TTFT,
    )

    assert _ids(candidates) == ["c/best"]


def test_strict_model_has_no_effect_on_auto(
    catalog: CatalogConfig, make_request: RequestFactory
) -> None:
    candidates = resolve_candidates(
        make_request(), catalog, RoutePolicy(strict_model=True), _all_available, NO_TTFT
    )

    assert _ids(candidates) == ["a/cheap", "b/mid", "c/best"]


@pytest.mark.parametrize(
    ("model", "strategy", "expected"),
    [
        # The preferred provider's model first, then everyone else by the strategy.
        ("auto", RoutingStrategy.CHEAPEST, ["c/best", "a/cheap", "b/mid"]),
        ("auto", RoutingStrategy.BEST_QUALITY, ["c/best", "b/mid", "a/cheap"]),
        # An alias or a named model is the caller's own choice.
        ("tomato-cheap", RoutingStrategy.BEST_QUALITY, ["a/cheap", "b/mid", "c/best"]),
        ("mid", RoutingStrategy.CHEAPEST, ["b/mid", "a/cheap", "c/best"]),
    ],
)
def test_preferred_provider_goes_first_unless_the_request_chooses(
    catalog: CatalogConfig,
    make_request: RequestFactory,
    model: str,
    strategy: RoutingStrategy,
    expected: list[str],
) -> None:
    candidates = resolve_candidates(
        make_request(model=model),
        catalog,
        RoutePolicy(strategy=strategy),
        _all_available,
        NO_TTFT,
        preferred_provider="c",
    )

    assert _ids(candidates) == expected


def test_only_the_best_model_of_the_preferred_provider_moves_up(
    catalog: CatalogConfig, make_request: RequestFactory, make_deployment: DeploymentFactory
) -> None:
    second = make_deployment(
        id="c/second",
        provider="c",
        model_id="second",
        prices=TokenPrices(input=800, output=800, cached_input=80),
    )
    larger = catalog.model_copy(update={"deployments": (*catalog.deployments, second)})

    candidates = resolve_candidates(
        make_request(model="auto", max_tokens=100_000), larger, POLICY, _all_available, NO_TTFT, "c"
    )

    assert _ids(candidates) == ["c/second", "a/cheap", "b/mid", "c/best"]


@pytest.mark.parametrize("preferred", ["", "unknown"])
def test_a_preferred_provider_that_cannot_serve_changes_nothing(
    catalog: CatalogConfig, make_request: RequestFactory, preferred: str
) -> None:
    candidates = resolve_candidates(
        make_request(model="auto"), catalog, POLICY, _all_available, NO_TTFT, preferred
    )

    assert _ids(candidates) == ["a/cheap", "b/mid", "c/best"]
