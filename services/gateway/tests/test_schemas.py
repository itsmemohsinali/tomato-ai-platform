from collections.abc import Callable

import pytest
from pydantic import ValidationError

from tomato_gateway.schemas import ChatCompletionRequest, TokenUsage

RequestFactory = Callable[..., ChatCompletionRequest]


def test_more_than_one_choice_is_rejected(make_request: RequestFactory) -> None:
    with pytest.raises(ValidationError, match="only n=1"):
        make_request(n=2)


def test_empty_messages_parse_so_a_prompt_can_supply_them(make_request: RequestFactory) -> None:
    # The gateway refuses them after rendering when no prompt was named.
    assert make_request(messages=[]).messages == []


def test_unknown_role_is_rejected(make_request: RequestFactory) -> None:
    with pytest.raises(ValidationError):
        make_request(messages=[{"role": "robot", "content": "hi"}])


def test_provider_payload_keeps_unknown_fields_but_drops_gateway_fields(
    make_request: RequestFactory,
) -> None:
    request = make_request(
        stream=True,
        stream_options={"include_usage": True},
        seed=7,
        tomato_variables={"name": "Asha"},
    )

    payload = request.provider_payload()

    assert payload["seed"] == 7
    assert not {"model", "stream", "stream_options", "tomato_variables"} & payload.keys()


def test_output_limit_prefers_max_completion_tokens(make_request: RequestFactory) -> None:
    assert make_request(max_tokens=10, max_completion_tokens=20).output_token_limit == 20


def test_usage_round_trips_openai_shape() -> None:
    usage = TokenUsage.from_openai(
        {"prompt_tokens": 10, "completion_tokens": 5, "prompt_tokens_details": {"cached_tokens": 2}}
    )

    assert usage.to_openai() == {
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "total_tokens": 15,
        "prompt_tokens_details": {"cached_tokens": 2},
    }


def test_missing_usage_becomes_zero() -> None:
    assert TokenUsage.from_openai(None) == TokenUsage()
