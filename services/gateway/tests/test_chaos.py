import pytest

from tomato_gateway.chaos import parse_chaos


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("fail-provider=openai", {"openai"}),
        ("fail-provider=openai,anthropic", {"openai", "anthropic"}),
        (" Fail-Provider = OpenAI , Anthropic ", {"openai", "anthropic"}),
        ("latency=5; fail-provider=gemini", {"gemini"}),
    ],
)
def test_chaos_header_names_the_failing_providers(header: str, expected: set[str]) -> None:
    assert parse_chaos(header) == expected


@pytest.mark.parametrize("header", [None, "", "fail-provider=", "fail-provider", "nonsense"])
def test_chaos_header_without_providers_fails_nothing(header: str | None) -> None:
    assert parse_chaos(header) == frozenset()
