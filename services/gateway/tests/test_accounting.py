from collections.abc import Callable

import pytest

from tomato_common.money import TokenPrices
from tomato_common.projection import DeploymentConfig, RoutePolicy
from tomato_gateway.accounting import (
    Estimate,
    MeteredUsage,
    UsageMeter,
    cap_output_tokens,
    combine_metered,
    estimate_request,
)
from tomato_gateway.providers.anthropic import AnthropicStreamTranslator, to_openai_completion
from tomato_gateway.schemas import PROVIDER_USAGE_FIELD, ChatCompletionRequest, TokenUsage

DeploymentFactory = Callable[..., DeploymentConfig]
RequestFactory = Callable[..., ChatCompletionRequest]

# 40 characters: an estimated 10 prompt tokens.
PROMPT = "x" * 40


@pytest.fixture
def cheap(make_deployment: DeploymentFactory) -> DeploymentConfig:
    return make_deployment(
        id="a/cheap",
        max_output_tokens=1_000,
        prices=TokenPrices(input=1_000_000, output=1_000_000, cached_input=0),
    )


@pytest.fixture
def pricey(make_deployment: DeploymentFactory) -> DeploymentConfig:
    return make_deployment(
        id="b/pricey",
        max_output_tokens=500,
        prices=TokenPrices(input=3_000_000, output=9_000_000, cached_input=0),
    )


def _request(make_request: RequestFactory, **fields: object) -> ChatCompletionRequest:
    return make_request(messages=[{"role": "user", "content": PROMPT}], **fields)


def test_estimate_covers_the_most_expensive_candidate(
    make_request: RequestFactory, cheap: DeploymentConfig, pricey: DeploymentConfig
) -> None:
    estimate = estimate_request(_request(make_request, max_tokens=100), [cheap, pricey])

    # pricey: 10 prompt * 3 + 100 output * 9 micro-INR; tokens are the larger of the two.
    assert estimate.cost_micro_inr == 30 + 900
    assert estimate.tokens == 10 + 100


def test_estimate_without_an_output_cap_uses_each_deployment_maximum(
    make_request: RequestFactory, cheap: DeploymentConfig, pricey: DeploymentConfig
) -> None:
    estimate = estimate_request(_request(make_request), [cheap, pricey])

    assert estimate.cost_micro_inr == max(10 + 1_000, 30 + 500 * 9)
    assert estimate.tokens == 10 + 1_000


def test_estimate_never_exceeds_a_deployment_maximum_output(
    make_request: RequestFactory, pricey: DeploymentConfig
) -> None:
    estimate = estimate_request(_request(make_request, max_tokens=50_000), [pricey])

    assert estimate.tokens == 10 + 500


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({}, {"max_tokens": 200}),
        ({"max_tokens": 5_000}, {"max_tokens": 200}),
        ({"max_completion_tokens": 5_000}, {"max_completion_tokens": 200}),
        ({"max_tokens": 50}, {"max_tokens": 50}),
    ],
)
def test_route_output_cap_lowers_larger_requests_only(
    make_request: RequestFactory, fields: dict[str, int], expected: dict[str, int]
) -> None:
    capped = cap_output_tokens(make_request(**fields), RoutePolicy(max_output_tokens=200))

    assert capped.model_dump(include=set(expected)) == expected


def test_no_route_cap_leaves_the_request_unchanged(make_request: RequestFactory) -> None:
    request = make_request(max_tokens=5_000)

    assert cap_output_tokens(request, RoutePolicy()) is request


def test_meter_charges_reported_usage_at_each_token_price(
    make_request: RequestFactory, make_deployment: DeploymentFactory
) -> None:
    deployment = make_deployment(
        prices=TokenPrices(
            input=1_000_000, output=5_000_000, cached_input=100_000, cache_write=1_250_000
        )
    )
    meter = UsageMeter(deployment, make_request())
    meter.record_usage(
        TokenUsage(
            prompt_tokens=1_000, completion_tokens=10, cached_tokens=200, cache_write_tokens=400
        )
    )

    metered = meter.result()

    assert not metered.is_estimated
    assert metered.cost_micro_inr == 400 + 20 + 500 + 50


def test_meter_without_any_response_charges_the_estimated_prompt(
    make_request: RequestFactory, cheap: DeploymentConfig
) -> None:
    metered = UsageMeter(cheap, _request(make_request)).result()

    assert metered.is_estimated
    assert metered.usage == TokenUsage(prompt_tokens=10)
    assert metered.cost_micro_inr == 10


def test_meter_counts_tool_call_arguments_as_output(
    make_request: RequestFactory, cheap: DeploymentConfig
) -> None:
    meter = UsageMeter(cheap, _request(make_request))
    fragment = {"index": 0, "function": {"arguments": '{"order_id": "42"}'}}

    meter.record_chunk({"choices": [{"index": 0, "delta": {"tool_calls": [fragment]}}]})

    assert meter.result().usage.completion_tokens == 5


def test_anthropic_cache_writes_reach_accounting_but_not_the_openai_usage() -> None:
    usage = {
        "input_tokens": 10,
        "output_tokens": 5,
        "cache_read_input_tokens": 20,
        "cache_creation_input_tokens": 30,
    }

    completion = to_openai_completion(
        {"id": "m", "model": "claude", "content": [], "usage": usage}, created=0
    )

    assert completion.usage == TokenUsage(
        prompt_tokens=60, completion_tokens=5, cached_tokens=20, cache_write_tokens=30
    )
    assert completion.body["usage"]["prompt_tokens"] == 60
    assert "cache_write_tokens" not in str(completion.body["usage"])


def test_anthropic_stream_attaches_full_usage_to_the_last_chunk() -> None:
    translator = AnthropicStreamTranslator(created=0)
    translator.feed(
        {
            "type": "message_start",
            "message": {"id": "m", "model": "claude", "usage": {"input_tokens": 10}},
        }
    )
    translator.feed(
        {
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn"},
            "usage": {"output_tokens": 7, "cache_creation_input_tokens": 4},
        }
    )

    (last,) = translator.feed({"type": "message_stop"})

    assert last[PROVIDER_USAGE_FIELD] == TokenUsage(
        prompt_tokens=14, completion_tokens=7, cache_write_tokens=4
    )
    assert last["usage"]["completion_tokens"] == 7


def test_estimate_for_two_calls_is_doubled() -> None:
    assert Estimate(cost_micro_inr=130, tokens=50).times(2) == Estimate(260, 100)


def test_calls_of_one_request_are_charged_together() -> None:
    first = MeteredUsage(
        TokenUsage(prompt_tokens=9, completion_tokens=4, cached_tokens=2), 13, is_estimated=False
    )
    repair = MeteredUsage(
        TokenUsage(prompt_tokens=20, completion_tokens=6, cache_write_tokens=3), 40, True
    )

    combined = combine_metered([first, repair])

    assert combined == MeteredUsage(
        TokenUsage(prompt_tokens=29, completion_tokens=10, cached_tokens=2, cache_write_tokens=3),
        53,
        is_estimated=True,
    )
    assert combine_metered([first]) is first
    assert combine_metered([]) is None
