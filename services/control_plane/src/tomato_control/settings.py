from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class ControlPlaneSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TOMATO_", extra="ignore", frozen=True)

    database_url: str = "postgresql+asyncpg://tomato:tomato@localhost:5432/tomato"
    redis_state_url: str = "redis://localhost:6379/0"

    jwt_issuer: str = "tomato-control-plane"
    jwt_signing_key_id: str
    jwt_private_key: SecretStr
    api_key_lifetime_days: int = Field(default=365, gt=0)

    default_org_slug: str = "tomato"
    default_org_name: str = "Tomato"

    # Bearer token of the admin API (`/api/v1`); without it that API is not mounted.
    admin_token: SecretStr | None = Field(default=None, min_length=32)
    test_hooks_enabled: bool = False
    # Trace store of the dashboard and trace views: http://user:password@host:8123/database, the
    # password URL-encoded. Without it those endpoints answer 503; everything else still works.
    clickhouse_url: SecretStr | None = None
    # A gateway replica on the private network, asked which providers have a key and answer.
    gateway_url: str | None = None
    gateway_timeout_s: float = Field(default=8.0, gt=0)
    clickhouse_timeout_s: float = Field(default=10.0, gt=0)
    cors_allowed_origins: list[str] = Field(default_factory=list)

    log_level: str = "INFO"
    log_json: bool = True
