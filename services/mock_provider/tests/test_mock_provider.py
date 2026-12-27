from collections.abc import AsyncIterator

import httpx
import orjson
import pytest

from tomato_mock_provider.app import PROGRAM, app

CHAT = {"model": "m", "messages": [{"role": "user", "content": "hi"}]}


@pytest.fixture
async def mock() -> AsyncIterator[httpx.AsyncClient]:
    PROGRAM.reset()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://mock") as client:
        yield client


async def test_programmed_failures_are_served_in_order_then_success(
    mock: httpx.AsyncClient,
) -> None:
    await mock.post(
        "/_program", json={"provider": "openai", "mode": "status", "value": 503, "times": 1}
    )
    await mock.post(
        "/_program", json={"provider": "openai", "mode": "rate_limited", "value": 7, "times": 1}
    )

    first = await mock.post("/openai/v1/chat/completions", json=CHAT)
    second = await mock.post("/openai/v1/chat/completions", json=CHAT)
    third = await mock.post("/openai/v1/chat/completions", json=CHAT)

    assert (first.status_code, second.status_code, third.status_code) == (503, 429, 200)
    assert second.headers["retry-after"] == "7"
    assert third.json()["choices"][0]["message"]["content"] == "Hello from openai."
    assert (await mock.get("/_calls")).json() == {"openai": 3}


async def test_lasting_default_applies_until_reset(mock: httpx.AsyncClient) -> None:
    await mock.post("/_program", json={"provider": "anthropic", "mode": "status", "value": 500})

    failing = [
        (await mock.post("/anthropic/v1/messages", json={**CHAT, "max_tokens": 5})).status_code
        for _ in range(3)
    ]
    await mock.delete("/_program")
    recovered = await mock.post("/anthropic/v1/messages", json={**CHAT, "max_tokens": 5})

    assert failing == [500, 500, 500]
    assert recovered.json()["content"][0]["text"] == "Hello from anthropic."


async def test_long_answers_have_the_asked_number_of_words(
    mock: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("tomato_mock_provider.app.WORD_PAUSE_S", 0)
    messages = [{"role": "user", "content": "[mock:words=30] tell me more"}]
    streamed = await mock.post(
        "/openai/v1/chat/completions", json={"model": "m", "messages": messages, "stream": True}
    )

    assert streamed.text.count('"content":"word "') == 30


async def test_streams_end_with_the_provider_specific_terminator(mock: httpx.AsyncClient) -> None:
    openai = await mock.post("/openai/v1/chat/completions", json={**CHAT, "stream": True})
    anthropic = await mock.post("/anthropic/v1/messages", json={**CHAT, "stream": True})

    assert openai.text.endswith("data: [DONE]\n\n")
    assert anthropic.text.rstrip().endswith('{"type":"message_stop"}')


def _ask(content: str, **extra: object) -> dict[str, object]:
    return {"model": "m", "messages": [{"role": "user", "content": content}], **extra}


async def _openai_text(mock: httpx.AsyncClient, body: dict[str, object]) -> str:
    response = await mock.post("/openai/v1/chat/completions", json=body)
    text: str = response.json()["choices"][0]["message"]["content"]
    return text


async def test_echo_marker_repeats_the_last_user_message(mock: httpx.AsyncClient) -> None:
    text = "[mock:echo] my number is [PHONE_1]"

    assert await _openai_text(mock, _ask(text)) == text


async def test_json_request_gets_a_json_answer_from_either_wire_format(
    mock: httpx.AsyncClient,
) -> None:
    openai = await _openai_text(mock, _ask("hi", response_format={"type": "json_object"}))
    anthropic = await mock.post(
        "/anthropic/v1/messages",
        json={**_ask("hi"), "max_tokens": 5, "system": "Reply with only a JSON object."},
    )

    assert openai == '{"answer": "Hello from openai."}'
    assert anthropic.json()["content"][0]["text"] == '{"answer": "Hello from anthropic."}'


async def test_json_bad_once_is_fixed_by_the_repair_call(mock: httpx.AsyncClient) -> None:
    ask = _ask("[mock:json-bad-once] order?", response_format={"type": "json_object"})
    first = await _openai_text(mock, ask)
    repair = {
        **ask,
        "messages": [
            *ask["messages"],  # type: ignore[misc]
            {"role": "assistant", "content": first},
            {"role": "user", "content": "Fix it."},
        ],
    }

    assert first == '{"answer": "Hello'
    assert await _openai_text(mock, repair) == '{"answer": "Hello from openai."}'


async def test_json_bad_always_stays_broken_on_repair(mock: httpx.AsyncClient) -> None:
    ask = _ask("[mock:json-bad-always] order?", response_format={"type": "json_object"})
    first = await _openai_text(mock, ask)
    repair = {
        **ask,
        "messages": [
            *ask["messages"],  # type: ignore[misc]
            {"role": "assistant", "content": first},
            {"role": "user", "content": "Fix it."},
        ],
    }

    assert await _openai_text(mock, repair) == first == '{"answer": "Hello'


FACTS = (
    "Order TMT-1 from MTR: total ₹{total}, delivered {hours} hours ago, already refunded "
    "₹{refunded}. The customer asks for ₹{asked}. Reason: cold food"
)
SHORT_POLICY = "Refund what is asked, up to what is left."
FULL_POLICY = SHORT_POLICY + " Only within 48 hours of delivery. Above ₹1,000 escalate."


@pytest.mark.parametrize(
    ("facts", "short", "full"),
    [
        ((450, 2, 0, 150), ("approve", 150), ("approve", 150)),
        ((500, 5, 500, 200), ("deny", 0), ("deny", 0)),
        ((900, 6, 600, 500), ("approve", 300), ("approve", 300)),
        ((480, 49, 0, 200), ("approve", 200), ("deny", 0)),
        ((2400, 3, 0, 2400), ("approve", 2400), ("escalate", 2400)),
    ],
    ids=["plain", "nothing-left", "partial", "window", "escalation"],
)
async def test_refund_brain_applies_only_the_rules_its_system_prompt_states(
    mock: httpx.AsyncClient,
    facts: tuple[int, int, int, int],
    short: tuple[str, int],
    full: tuple[str, int],
) -> None:
    total, hours, refunded, asked = facts
    user = FACTS.format(total=total, hours=hours, refunded=refunded, asked=asked)

    def ask(policy: str) -> dict[str, object]:
        messages = [{"role": "system", "content": policy}, {"role": "user", "content": user}]
        return {"model": "m", "messages": messages, "response_format": {"type": "json_object"}}

    answers = [await _openai_text(mock, ask(policy)) for policy in (SHORT_POLICY, FULL_POLICY)]
    anthropic = await mock.post(
        "/anthropic/v1/messages",
        json={
            **_ask(user),
            "max_tokens": 50,
            "system": FULL_POLICY + " Reply with only a JSON object.",
        },
    )

    expected = [
        f'{{"decision":"{decision}","amount_inr":{amount}}}' for decision, amount in (short, full)
    ]
    assert answers == expected
    assert anthropic.json()["content"][0]["text"] == expected[1]


AGENT_TOOL_NAMES = ("get_order", "check_refund_eligibility", "issue_refund", "escalate_to_human")


async def test_refund_agent_tools_follow_the_script_in_anthropic_format(
    mock: httpx.AsyncClient,
) -> None:
    order = {"order_id": "TMT-2001", "total_inr": 520}
    body = {
        "model": "claude-haiku-5-5",
        "max_tokens": 256,
        "tools": [{"name": name, "input_schema": {"type": "object"}} for name in AGENT_TOOL_NAMES],
        "messages": [
            {"role": "user", "content": [{"type": "text", "text": "TMT-2001 came late, ₹90"}]},
            {
                "role": "assistant",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "t1",
                        "name": "get_order",
                        "input": {"order_id": "TMT-2001"},
                    }
                ],
            },
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "t1",
                        "content": orjson.dumps(order).decode(),
                    }
                ],
            },
        ],
    }

    response = await mock.post("/anthropic/v1/messages", json=body)

    block = response.json()["content"][0]
    assert response.json()["stop_reason"] == "tool_use"
    assert (block["name"], block["input"]) == (
        "check_refund_eligibility",
        {"order_id": "TMT-2001", "reason": "late_delivery"},
    )


async def test_refund_agent_script_refunds_the_asked_amount_in_openai_format(
    mock: httpx.AsyncClient,
) -> None:
    verdict = {
        "order_id": "TMT-2001",
        "eligible": True,
        "reason": "",
        "max_refund_inr": 520,
        "escalation_above_inr": 1000,
    }
    call = {
        "id": "c1",
        "type": "function",
        "function": {
            "name": "check_refund_eligibility",
            "arguments": '{"order_id": "TMT-2001", "reason": "late_delivery"}',
        },
    }
    body = {
        "model": "gpt-4.1-mini",
        "tools": [
            {"type": "function", "function": {"name": name, "parameters": {}}}
            for name in AGENT_TOOL_NAMES
        ],
        "messages": [
            {"role": "user", "content": "TMT-2001 came late, ₹90"},
            {"role": "assistant", "content": None, "tool_calls": [call]},
            {"role": "tool", "tool_call_id": "c1", "content": orjson.dumps(verdict).decode()},
        ],
    }

    response = await mock.post("/openai/v1/chat/completions", json=body)

    tool_call = response.json()["choices"][0]["message"]["tool_calls"][0]
    assert tool_call["function"]["name"] == "issue_refund"
    assert orjson.loads(tool_call["function"]["arguments"]) == {
        "order_id": "TMT-2001",
        "amount_inr": "90",
        "reason": "late_delivery",
        "idempotency_key": "TMT-2001-late_delivery",
    }


async def test_other_tool_requests_keep_calling_the_first_tool(mock: httpx.AsyncClient) -> None:
    body = {**CHAT, "tools": [{"type": "function", "function": {"name": "get_weather"}}]}

    response = await mock.post("/openai/v1/chat/completions", json=body)

    tool_call = response.json()["choices"][0]["message"]["tool_calls"][0]
    assert tool_call == {
        "id": "call_mock",
        "type": "function",
        "function": {"name": "get_weather", "arguments": "{}"},
    }


async def test_model_list_answers_the_provider_check_without_counting_as_a_call(
    mock: httpx.AsyncClient,
) -> None:
    assert (await mock.get("/anthropic/v1/models")).status_code == 200
    assert (await mock.get("/_calls")).json() == {}
