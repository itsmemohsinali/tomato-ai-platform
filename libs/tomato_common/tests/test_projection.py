import pytest
from pydantic import ValidationError

from tomato_common.projection import (
    BudgetPolicy,
    CachePolicy,
    GuardrailPolicy,
    PiiMode,
    RoutePolicy,
    TeamConfig,
)


def test_team_config_projected_before_limits_existed_still_parses() -> None:
    old_json = '{"version": 1, "team_id": "t", "org_id": "o", "is_active": true}'

    config = TeamConfig.model_validate_json(old_json)

    assert config.key_rpm == {}
    assert config.budget is None
    assert config.blocked_topics == ()


def test_budget_needs_at_least_one_limit() -> None:
    with pytest.raises(ValidationError, match="rupee limit, a token limit, or both"):
        BudgetPolicy()


@pytest.mark.parametrize("limits", [{"limit_micro_inr": -1}, {"limit_tokens": -1}])
def test_budget_limits_cannot_be_negative(limits: dict[str, int]) -> None:
    with pytest.raises(ValidationError):
        BudgetPolicy.model_validate(limits)


def test_a_zero_budget_is_a_valid_limit() -> None:
    assert BudgetPolicy(limit_micro_inr=0).limit_micro_inr == 0


def test_route_output_cap_must_be_positive() -> None:
    with pytest.raises(ValidationError):
        RoutePolicy(max_output_tokens=0)


def test_route_cache_defaults_to_on_for_an_hour() -> None:
    cache = RoutePolicy().cache

    assert cache == CachePolicy(enabled=True, ttl_s=3_600, allow_high_temperature=False)
    assert (cache.semantic, cache.threshold) == (True, 0.92)


def test_route_projected_before_the_cache_existed_still_parses() -> None:
    old_json = '{"strategy": "fastest", "max_attempts": 3}'

    policy = RoutePolicy.model_validate_json(old_json)

    assert policy.cache == CachePolicy()


@pytest.mark.parametrize("ttl_s", [59, 604_801])
def test_cache_ttl_outside_one_minute_to_one_week_is_rejected(ttl_s: int) -> None:
    with pytest.raises(ValidationError):
        CachePolicy(ttl_s=ttl_s)


@pytest.mark.parametrize("ttl_s", [60, 604_800])
def test_cache_ttl_bounds_are_inclusive(ttl_s: int) -> None:
    assert CachePolicy(ttl_s=ttl_s).ttl_s == ttl_s


@pytest.mark.parametrize("threshold", [0.79, 1.01])
def test_cache_threshold_too_low_to_be_safe_or_above_one_is_rejected(threshold: float) -> None:
    with pytest.raises(ValidationError):
        CachePolicy(threshold=threshold)


def test_cache_settings_projected_before_meaning_match_still_parse() -> None:
    assert CachePolicy.model_validate_json('{"ttl_s": 600}') == CachePolicy(ttl_s=600)


def test_route_guardrails_default_to_redact_with_schema_repair() -> None:
    assert RoutePolicy().guardrails == GuardrailPolicy(pii_mode=PiiMode.REDACT, schema_repair=True)


def test_route_projected_before_guardrails_existed_still_parses() -> None:
    policy = RoutePolicy.model_validate_json('{"strategy": "cheapest"}')

    assert policy.guardrails == GuardrailPolicy()


def test_unknown_pii_mode_is_rejected() -> None:
    with pytest.raises(ValidationError):
        GuardrailPolicy.model_validate({"pii_mode": "mask"})
