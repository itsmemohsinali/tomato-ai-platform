from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class McpSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TOMATO_", extra="ignore", frozen=True)

    # What an AI app sends as `Authorization: Bearer ...`. Separate from the admin token, so it
    # can be handed out and replaced on its own.
    mcp_token: SecretStr = Field(min_length=32)
    # The host name AI apps connect to; requests for another host are refused.
    mcp_public_host: str = "localhost"

    # http://user:password@host:8123/database, the password URL-encoded.
    clickhouse_url: SecretStr
    clickhouse_timeout_s: float = Field(default=10.0, gt=0)
    max_parallel_queries: int = Field(default=4, gt=0)

    control_plane_url: str
    control_plane_timeout_s: float = Field(default=10.0, gt=0)
    admin_token: SecretStr = Field(min_length=32)

    log_level: str = "INFO"
    log_json: bool = True
