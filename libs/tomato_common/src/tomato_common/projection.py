"""Config contract between the control plane (writer) and the gateway (reader).

The control plane projects its Postgres state into Redis using these models; the gateway
reads them from Redis and keeps them in memory, so Postgres never sits on the hot path.
"""

from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from tomato_common.money import TokenPrices

CATALOG_KEY = "cfg:catalog"
CONFIG_CHANNEL = "cfg:updates"


def team_config_key(team_id: str) -> str:
    return f"cfg:team:{{{team_id}}}"


def revoked_api_key_key(team_id: str, key_id: str) -> str:
    return f"revoked:{{{team_id}}}:{key_id}"


DEFAULT_ROUTE = "default"
ROUTE_NAME_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,63}$"


class RoutingStrategy(StrEnum):
    CHEAPEST = "cheapest"
    FASTEST = "fastest"
    BEST_QUALITY = "best_quality"


class ProviderConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    adapter: Literal["openai_compatible", "anthropic"]
    base_url: str


class DeploymentConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    provider: str
    model_id: str
    tier: Literal["small", "large"]
    context_window: int = Field(gt=0)
    max_output_tokens: int = Field(gt=0)
    supports_tools: bool
    supports_vision: bool
    supports_forced_tool_choice: bool
    prices: TokenPrices
    quality_score: float = Field(ge=0, le=1)
    request_overrides: dict[str, Any] = Field(default_factory=dict)


class CatalogConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    version: int
    providers: tuple[ProviderConfig, ...]
    deployments: tuple[DeploymentConfig, ...]


class CachePolicy(BaseModel):
    """Whether a route's answers are reused, and for how long."""

    model_config = ConfigDict(frozen=True)

    enabled: bool = True
    # Bounded so a typo cannot keep answers for a year or churn the cache every few seconds.
    ttl_s: int = Field(default=3_600, ge=60, le=604_800)
    # Requests asking for variety (temperature above 0.3) are cached only on routes that opt in.
    allow_high_temperature: bool = False
    # Also reuse the answer to a question with the same meaning in other words.
    semantic: bool = True
    # Cosine similarity two wordings need, once their telling words are the same.
    threshold: float = Field(default=0.92, ge=0.8, le=1)


class PiiMode(StrEnum):
    # Personal data is replaced by typed placeholders before the provider sees the request.
    REDACT = "redact"
    # A request holding personal data is refused.
    BLOCK = "block"


class GuardrailPolicy(BaseModel):
    """What a route does with personal data in requests and with invalid JSON answers."""

    model_config = ConfigDict(frozen=True)

    pii_mode: PiiMode = PiiMode.REDACT
    # An answer that does not match the requested JSON schema gets one corrective call.
    schema_repair: bool = True


class ShadowPolicy(BaseModel):
    """A candidate deployment that receives a sampled copy of the route's traffic.

    The copy is made after the user's answer is sent and is never shown to anyone, so a
    candidate can be compared against production on real requests without risk.
    """

    model_config = ConfigDict(frozen=True)

    deployment: str = Field(min_length=1, max_length=200)
    # Share of the route's successful requests copied to the candidate.
    sample_rate: float = Field(ge=0, le=1)


class RoutePolicy(BaseModel):
    """How one named use case of a team picks models and survives provider failures."""

    model_config = ConfigDict(frozen=True)

    strategy: RoutingStrategy = RoutingStrategy.CHEAPEST
    # Allow-list of deployment ids; empty means every deployment the team may use.
    candidates: tuple[str, ...] = ()
    strict_model: bool = False
    max_attempts: int = Field(default=4, ge=1, le=10)
    per_attempt_timeout_ms: int = Field(default=60_000, gt=0)
    ttft_timeout_ms: int = Field(default=15_000, gt=0)
    total_deadline_ms: int = Field(default=120_000, gt=0)
    # Upper bound on output tokens for every request of this route; caps cost and reservations.
    max_output_tokens: int | None = Field(default=None, gt=0)
    cache: CachePolicy = Field(default_factory=CachePolicy)
    guardrails: GuardrailPolicy = Field(default_factory=GuardrailPolicy)
    shadow: ShadowPolicy | None = None

    @model_validator(mode="after")
    def _timeouts_fit_the_deadline(self) -> "RoutePolicy":
        if max(self.per_attempt_timeout_ms, self.ttft_timeout_ms) > self.total_deadline_ms:
            raise ValueError("attempt and TTFT timeouts must not exceed total_deadline_ms")
        return self


class BudgetPolicy(BaseModel):
    """Monthly spending limits of one team; a limit left as None is not enforced."""

    model_config = ConfigDict(frozen=True)

    limit_micro_inr: int | None = Field(default=None, ge=0)
    limit_tokens: int | None = Field(default=None, ge=0)
    # Strict: a request must fit its full estimated cost, or it is refused.
    strict: bool = False

    @model_validator(mode="after")
    def _sets_a_limit(self) -> "BudgetPolicy":
        if self.limit_micro_inr is None and self.limit_tokens is None:
            raise ValueError("a budget needs a rupee limit, a token limit, or both")
        return self


class PromptMessage(BaseModel):
    model_config = ConfigDict(frozen=True)

    role: Literal["system", "developer", "user", "assistant"]
    content: str


class PromptVersionConfig(BaseModel):
    """One immutable prompt version: chat messages with `{{name}}` placeholders, and the JSON
    schema the request's `tomato_variables` must match (it names every placeholder)."""

    model_config = ConfigDict(frozen=True)

    messages: tuple[PromptMessage, ...] = Field(min_length=1)
    variables_schema: dict[str, Any]
    # Used only when the caller sets no temperature.
    temperature: float | None = Field(default=None, ge=0, le=2)
    # OpenAI `response_format` (`json_object` or `json_schema`), used only when the caller sets
    # none; the gateway then checks and repairs the answer as for any JSON request.
    response_format: dict[str, Any] | None = None


class PromptConfig(BaseModel):
    """Every version of one prompt (evals call exact versions) and where each label points."""

    model_config = ConfigDict(frozen=True)

    versions: dict[int, PromptVersionConfig]
    labels: dict[str, int] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _labels_point_at_versions(self) -> "PromptConfig":
        if unknown := sorted(set(self.labels.values()) - self.versions.keys()):
            raise ValueError(f"labels point at unknown versions: {unknown}")
        return self


def _default_routes() -> dict[str, RoutePolicy]:
    return {DEFAULT_ROUTE: RoutePolicy()}


class TeamConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    version: int
    team_id: str
    org_id: str
    is_active: bool
    routes: dict[str, RoutePolicy] = Field(default_factory=_default_routes)
    # Requests per minute by API key id; keys without a limit are absent.
    key_rpm: dict[str, int] = Field(default_factory=dict)
    budget: BudgetPolicy | None = None
    # Subjects this team's users may not ask about; a matching request is refused.
    blocked_topics: tuple[str, ...] = ()
    # Registry prompts by name; requests pick one with `X-Tomato-Prompt`.
    prompts: dict[str, PromptConfig] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _has_default_route(self) -> "TeamConfig":
        if DEFAULT_ROUTE not in self.routes:
            raise ValueError(f"routes must include '{DEFAULT_ROUTE}'")
        return self


class TeamConfigUpdate(BaseModel):
    kind: Literal["team"] = "team"
    config: TeamConfig


class CatalogUpdate(BaseModel):
    kind: Literal["catalog"] = "catalog"
    config: CatalogConfig


class ConfigUpdate(BaseModel):
    """Message published on CONFIG_CHANNEL; carries the full new config to avoid a re-read race."""

    update: Annotated[TeamConfigUpdate | CatalogUpdate, Field(discriminator="kind")]
