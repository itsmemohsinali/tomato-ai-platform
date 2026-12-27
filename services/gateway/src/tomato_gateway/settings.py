from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class BreakerSettings(BaseModel):
    """Circuit breaker thresholds, shared by every replica through Redis."""

    window_s: int = Field(default=30, gt=0)
    min_calls: int = Field(default=10, gt=0)
    failure_rate_pct: int = Field(default=50, ge=1, le=100)
    consecutive_failures: int = Field(default=5, gt=0)
    cooldown_ms: int = Field(default=30_000, gt=0)
    max_cooldown_ms: int = Field(default=300_000, gt=0)
    probe_successes: int = Field(default=3, gt=0)
    probe_ttl_ms: int = Field(default=10_000, gt=0)

    @model_validator(mode="after")
    def _cooldown_within_cap(self) -> "BreakerSettings":
        if self.cooldown_ms > self.max_cooldown_ms:
            raise ValueError("cooldown_ms must not exceed max_cooldown_ms")
        return self


class GatewaySettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="TOMATO_", env_nested_delimiter="__", extra="ignore", frozen=True
    )

    redis_state_url: str = "redis://localhost:6379/0"
    # Redis sits on every request's path: a slow call must fail fast, not hold the request.
    redis_timeout_s: float = Field(default=0.5, gt=0)

    jwt_issuer: str = "tomato-control-plane"
    jwt_public_keys: dict[str, str] = Field(min_length=1)

    provider_api_keys: dict[str, SecretStr] = Field(default_factory=dict)
    # Asked first when neither the request nor an alias names a model; the route's strategy picks
    # among its models and orders everyone else behind it. Unset: the strategy decides alone.
    preferred_provider: str | None = None
    provider_connect_timeout_s: float = Field(default=2.0, gt=0)
    provider_max_connections: int = Field(default=200, gt=0)
    provider_check_timeout_s: float = Field(default=5.0, gt=0)
    # A stream that sends no bytes for this long is treated as a failed provider.
    stream_idle_timeout_s: float = Field(default=30.0, gt=0)

    retry_backoff_base_s: float = Field(default=0.1, gt=0)
    retry_backoff_cap_s: float = Field(default=2.0, gt=0)
    rate_limit_cooldown_default_s: float = Field(default=1.0, gt=0)
    rate_limit_cooldown_max_s: float = Field(default=60.0, gt=0)
    breaker: BreakerSettings = Field(default_factory=BreakerSettings)
    ttft_ewma_alpha: float = Field(default=0.2, gt=0, le=1)
    ttft_stats_ttl_s: int = Field(default=3_600, gt=0)
    max_background_tasks: int = Field(default=10_000, gt=0)

    # A reservation left by a crashed replica expires after this long.
    budget_reservation_ttl_s: int = Field(default=300, gt=0)
    # How long a replica serves teams with a budget while it cannot reach Redis.
    budget_fail_open_s: float = Field(default=60.0, ge=0)

    # The trace stream keeps about this many events while no worker reads it.
    trace_stream_max_len: int = Field(default=1_000_000, gt=0)
    # Runs after the answer, so patience costs the caller nothing; a short burst of traffic on
    # one process already delays a write by more than 50 ms.
    trace_emit_timeout_s: float = Field(default=2.0, gt=0)
    # Shadow events are larger and only sampled; the cap bounds Redis memory if no worker runs.
    shadow_stream_max_len: int = Field(default=100_000, gt=0)

    # The response cache is off unless its Redis is configured.
    redis_cache_url: str | None = None
    # A cache lookup that takes longer than this is a miss; the provider is faster to ask.
    redis_cache_timeout_s: float = Field(default=0.05, gt=0)
    cache_max_entry_bytes: int = Field(default=256 * 1024, gt=0)
    # The embedding server of the cache's meaning layer; unset leaves exact matches only.
    tei_url: str | None = None
    # Spent only when a likely answer is cached: still far less than asking a provider.
    tei_timeout_s: float = Field(default=0.2, gt=0)

    # Internal Prometheus port, never routed by Caddy; unset means no metrics server.
    metrics_port: int | None = Field(default=None, ge=1, le=65_535)

    max_request_bytes: int = Field(default=10 * 1024 * 1024, gt=0)
    stream_heartbeat_s: float = Field(default=15.0, gt=0)
    max_cached_teams: int = Field(default=10_000, gt=0)

    test_hooks_enabled: bool = False

    log_level: str = "INFO"
    log_json: bool = True

    @field_validator("provider_api_keys")
    @classmethod
    def _drop_blank_keys(cls, keys: dict[str, SecretStr]) -> dict[str, SecretStr]:
        """A blank `TOMATO_PROVIDER_API_KEYS__X=` line means the provider is not configured."""
        return {name: key for name, key in keys.items() if key.get_secret_value().strip()}
