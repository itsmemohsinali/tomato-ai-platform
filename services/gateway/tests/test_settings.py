import pytest

from tomato_gateway.settings import GatewaySettings


def test_provider_keys_are_read_from_nested_env_vars_and_blank_ones_ignored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TOMATO_JWT_PUBLIC_KEYS", '{"k1": "abc"}')
    monkeypatch.setenv("TOMATO_PROVIDER_API_KEYS__OPENAI", "sk-openai")
    monkeypatch.setenv("TOMATO_PROVIDER_API_KEYS__GEMINI", "  ")

    settings = GatewaySettings()

    assert set(settings.provider_api_keys) == {"openai"}
    assert settings.provider_api_keys["openai"].get_secret_value() == "sk-openai"


def test_public_keys_are_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TOMATO_JWT_PUBLIC_KEYS", raising=False)

    with pytest.raises(ValueError, match="jwt_public_keys"):
        GatewaySettings()


def test_cache_and_metrics_are_off_unless_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TOMATO_JWT_PUBLIC_KEYS", '{"k1": "abc"}')
    monkeypatch.delenv("TOMATO_REDIS_CACHE_URL", raising=False)
    monkeypatch.delenv("TOMATO_TEI_URL", raising=False)
    monkeypatch.delenv("TOMATO_METRICS_PORT", raising=False)

    settings = GatewaySettings()

    assert settings.redis_cache_url is None
    assert settings.tei_url is None
    assert settings.metrics_port is None


def test_cache_url_and_metrics_port_are_read_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TOMATO_JWT_PUBLIC_KEYS", '{"k1": "abc"}')
    monkeypatch.setenv("TOMATO_REDIS_CACHE_URL", "redis://redis-cache:6379/0")
    monkeypatch.setenv("TOMATO_TEI_URL", "http://embeddings:80")
    monkeypatch.setenv("TOMATO_METRICS_PORT", "9100")

    settings = GatewaySettings()

    assert settings.redis_cache_url == "redis://redis-cache:6379/0"
    assert settings.tei_url == "http://embeddings:80"
    assert settings.metrics_port == 9100
