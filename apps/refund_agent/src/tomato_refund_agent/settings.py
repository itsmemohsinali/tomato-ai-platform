from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class AgentSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TOMATO_AGENT_", extra="ignore", frozen=True)

    # The app's own database; it shares nothing with the platform.
    database_url: str = "postgresql+asyncpg://tomato:tomato@localhost:5432/orders"
    gateway_url: str = "http://localhost:8000"
    # The `refund-agent` team's key (`tomato-control create-team`); the API needs it, `seed`
    # does not.
    api_key: SecretStr = SecretStr("")
    route: str = "refund-agent"
    prompt: str = "refund-agent@production"
    model: str = "auto"
    max_tool_steps: int = Field(default=8, ge=1, le=20)
    call_timeout_s: float = Field(default=60.0, gt=0)
    log_level: str = "INFO"
    log_json: bool = True
