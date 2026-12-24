import socket

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from tomato_common.streams import ConsumerOptions


class WorkerSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="TOMATO_", env_nested_delimiter="__", extra="ignore", frozen=True
    )

    redis_state_url: str = "redis://localhost:6379/0"
    # Added to the blocking read time: how long a Redis call may take beyond waiting for work.
    redis_timeout_s: float = Field(default=5.0, gt=0)

    clickhouse_host: str = "localhost"
    clickhouse_port: int = Field(default=8123, gt=0)
    clickhouse_user: str = "default"
    clickhouse_password: SecretStr = SecretStr("")
    clickhouse_database: str = "tomato"
    clickhouse_secure: bool = False
    clickhouse_connect_timeout_s: float = Field(default=5.0, gt=0)
    clickhouse_timeout_s: float = Field(default=30.0, gt=0)

    # Unique per running worker; the container hostname is.
    consumer_name: str = Field(default_factory=socket.gethostname, min_length=1)
    stream: ConsumerOptions = Field(default_factory=ConsumerOptions)

    # Shadow worker (`tomato-workers shadow`): replays through the gateway as `platform-shadow`.
    gateway_url: str = "http://localhost:8000"
    shadow_api_key: SecretStr = SecretStr("")
    # Replays in flight at once: each is a model call on the candidate.
    shadow_concurrency: int = Field(default=8, gt=0, le=256)
    shadow_timeout_s: float = Field(default=120.0, gt=0)
    # Small batches: each message is a model call. One left unacknowledged for 5 minutes
    # belongs to a worker that died or is stuck.
    shadow_stream: ConsumerOptions = Field(
        default_factory=lambda: ConsumerOptions(batch_size=16, claim_idle_ms=300_000)
    )

    log_level: str = "INFO"
    log_json: bool = True
