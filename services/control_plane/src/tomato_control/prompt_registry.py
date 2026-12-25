"""Prompt registry: prompts, immutable versions and movable labels.

Every change runs in one transaction that also writes its audit entry and bumps the team's
config version; the new team config is published after commit, so the gateway serves a
promoted version from its next request without a deploy.
"""

import hashlib
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from jsonschema.exceptions import SchemaError
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tomato_common.ids import new_id
from tomato_common.json_schema import canonical_json, compiled_validator, has_external_ref
from tomato_common.projection import PromptMessage, TeamConfig
from tomato_common.prompts import PROMPT_LABEL_PATTERN, PROMPT_NAME_PATTERN, placeholders
from tomato_control.models import Prompt, PromptVersion
from tomato_control.projection import ConfigProjector
from tomato_control.repositories import (
    AuditRepository,
    PromptRepository,
    PromptRows,
    TeamRepository,
)
from tomato_control.services import TeamNotFoundError, current_config, touch_team

# Every version of every prompt is projected into the team's config, which each gateway
# holds in memory; these caps keep that config small.
MAX_PROMPTS_PER_TEAM = 50
MAX_VERSIONS_PER_PROMPT = 100
MAX_VERSION_BYTES = 32_000
MAX_TEMPLATE_MESSAGES = 20
EMPTY_VARIABLES_SCHEMA: dict[str, Any] = {"type": "object", "properties": {}}


class PromptNotFoundError(LookupError):
    pass


class PromptVersionNotFoundError(LookupError):
    pass


class PromptExistsError(ValueError):
    pass


class PromptVersionUnchangedError(ValueError):
    """The new version would be identical to the latest one."""


class InvalidPromptError(ValueError):
    pass


class PromptVersionDraft(BaseModel):
    messages: list[PromptMessage] = Field(min_length=1, max_length=MAX_TEMPLATE_MESSAGES)
    # A JSON Schema object whose properties are exactly the template's placeholders.
    variables_schema: dict[str, Any] = Field(default_factory=lambda: dict(EMPTY_VARIABLES_SCHEMA))
    temperature: float | None = Field(default=None, ge=0, le=2)
    # `{"type": "json_object"}` or `{"type": "json_schema", "json_schema": {"name", "schema"}}`.
    response_format: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class CheckedVersion:
    messages: list[dict[str, str]]
    variables_schema: dict[str, Any]
    temperature: float | None
    response_format: dict[str, Any] | None
    content_hash: str


def check_version(draft: PromptVersionDraft) -> CheckedVersion:
    """Validate a draft and complete its variables schema.

    The schema must declare exactly the placeholders the messages use. It is then closed
    (`additionalProperties: false`, every placeholder required), so a request with a missing,
    extra or wrongly typed variable fails one schema check in the gateway.
    """
    messages = [message.model_dump() for message in draft.messages]
    schema = draft.variables_schema
    if schema.get("type", "object") != "object":
        raise InvalidPromptError("variables_schema must describe a JSON object.")
    if has_external_ref(schema):
        raise InvalidPromptError("variables_schema may only use local $ref values ('#...').")
    declared = schema.get("properties", {})
    if not isinstance(declared, dict):
        raise InvalidPromptError("variables_schema.properties must be an object.")
    used = placeholders(message["content"] for message in messages)
    if missing := sorted(used - declared.keys()):
        raise InvalidPromptError(f"Placeholders without a variable definition: {missing}.")
    if unused := sorted(declared.keys() - used):
        raise InvalidPromptError(f"Variables not used by any message: {unused}.")
    closed = {
        **schema,
        "type": "object",
        "properties": declared,
        "required": sorted(used),
        "additionalProperties": False,
    }
    try:
        compiled_validator(canonical_json(closed))
    except SchemaError as exc:
        raise InvalidPromptError(
            f"variables_schema is not a valid JSON Schema: {exc.message}"
        ) from exc
    _check_response_format(draft.response_format)
    content = canonical_json(
        {
            "messages": messages,
            "variables_schema": closed,
            "temperature": draft.temperature,
            "response_format": draft.response_format,
        }
    )
    if len(content.encode()) > MAX_VERSION_BYTES:
        raise InvalidPromptError(f"A prompt version can be at most {MAX_VERSION_BYTES} bytes.")
    return CheckedVersion(
        messages=messages,
        variables_schema=closed,
        temperature=draft.temperature,
        response_format=draft.response_format,
        content_hash=hashlib.sha256(content.encode()).hexdigest(),
    )


def _check_response_format(response_format: dict[str, Any] | None) -> None:
    """The same rules the gateway applies to a caller's own `response_format`, checked at save
    time so a saved version can never fail every request that uses it."""
    if response_format is None:
        return
    kind = response_format.get("type")
    if kind == "json_object":
        return
    if kind != "json_schema":
        raise InvalidPromptError("response_format.type must be 'json_object' or 'json_schema'.")
    spec = response_format.get("json_schema")
    schema = spec.get("schema") if isinstance(spec, dict) else None
    if not isinstance(schema, dict):
        raise InvalidPromptError("response_format.json_schema.schema must be a JSON object.")
    if has_external_ref(schema):
        raise InvalidPromptError("response_format may only use local $ref values ('#...').")
    try:
        compiled_validator(canonical_json(schema))
    except SchemaError as exc:
        raise InvalidPromptError(
            f"response_format.json_schema.schema is not a valid JSON Schema: {exc.message}"
        ) from exc


class PromptService:
    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], projector: ConfigProjector
    ) -> None:
        self._sessions = sessions
        self._projector = projector

    async def create_prompt(
        self, actor: str, team_id: uuid.UUID, name: str, description: str = ""
    ) -> PromptRows:
        if not re.fullmatch(PROMPT_NAME_PATTERN, name):
            raise InvalidPromptError(
                "Prompt names use lower-case letters, digits and '-' (max 64)."
            )
        prompt = Prompt(id=new_id(), team_id=team_id, name=name, description=description)
        async with self._sessions() as session, session.begin():
            # Locking the team first makes the per-team count exact under concurrent creation.
            await touch_team(TeamRepository(session), team_id)
            prompts = PromptRepository(session)
            if await prompts.count_for_team(team_id) >= MAX_PROMPTS_PER_TEAM:
                raise InvalidPromptError(f"A team can have at most {MAX_PROMPTS_PER_TEAM} prompts.")
            if not await prompts.add_prompt(prompt):
                raise PromptExistsError(f"The team already has a prompt named '{name}'.")
            await AuditRepository(session).record(
                actor,
                "prompt.create",
                "prompt",
                str(prompt.id),
                {"team_id": str(team_id), "name": name},
            )
            # No version yet, so nothing for the gateway to serve: no publish needed.
            return await prompts.rows(await self._locked(prompts, prompt.id))

    async def add_version(
        self, actor: str, prompt_id: uuid.UUID, draft: PromptVersionDraft
    ) -> PromptRows:
        checked = check_version(draft)
        async with self._sessions() as session, session.begin():
            prompts = PromptRepository(session)
            prompt = await self._locked(prompts, prompt_id)
            latest = await prompts.latest_version(prompt_id)
            if latest is not None and latest.content_hash == checked.content_hash:
                raise PromptVersionUnchangedError(
                    f"This content is identical to version {latest.version}."
                )
            number = latest.version + 1 if latest is not None else 1
            if number > MAX_VERSIONS_PER_PROMPT:
                raise InvalidPromptError(
                    f"A prompt can have at most {MAX_VERSIONS_PER_PROMPT} versions."
                )
            await prompts.add_version(
                PromptVersion(
                    id=new_id(),
                    prompt_id=prompt_id,
                    version=number,
                    messages=checked.messages,
                    variables_schema=checked.variables_schema,
                    temperature=checked.temperature,
                    response_format=checked.response_format,
                    content_hash=checked.content_hash,
                )
            )
            await AuditRepository(session).record(
                actor, "prompt.version.create", "prompt", str(prompt_id), {"version": number}
            )
            config = await self._publishable(session, prompt.team_id)
            rows = await prompts.rows(prompt)
        await self._projector.publish_teams([config])
        return rows

    async def set_label(
        self, actor: str, prompt_id: uuid.UUID, label: str, version: int
    ) -> PromptRows:
        """Promote (or roll back): point the label at an existing version of this prompt."""
        if not re.fullmatch(PROMPT_LABEL_PATTERN, label):
            raise InvalidPromptError("Labels use lower-case letters, digits and '-' (max 32).")
        async with self._sessions() as session, session.begin():
            prompts = PromptRepository(session)
            prompt = await self._locked(prompts, prompt_id)
            if not await prompts.has_version(prompt_id, version):
                raise PromptVersionNotFoundError(
                    f"Prompt '{prompt.name}' has no version {version}."
                )
            previous = await prompts.set_label(prompt_id, label, version, datetime.now(UTC))
            await AuditRepository(session).record(
                actor,
                "prompt.label.set",
                "prompt",
                str(prompt_id),
                {"label": label, "from_version": previous, "to_version": version},
            )
            config = await self._publishable(session, prompt.team_id)
            rows = await prompts.rows(prompt)
        await self._projector.publish_teams([config])
        return rows

    async def get_prompt(self, prompt_id: uuid.UUID) -> PromptRows:
        async with self._sessions() as session:
            prompts = PromptRepository(session)
            prompt = await prompts.get(prompt_id)
            if prompt is None:
                raise PromptNotFoundError(f"Prompt '{prompt_id}' does not exist.")
            return await prompts.rows(prompt)

    async def list_prompts(
        self, team_id: uuid.UUID
    ) -> list[tuple[Prompt, int | None, dict[str, int]]]:
        async with self._sessions() as session:
            if await TeamRepository(session).get_team(team_id) is None:
                raise TeamNotFoundError(f"Team '{team_id}' does not exist.")
            return await PromptRepository(session).list_for_team(team_id)

    @staticmethod
    async def _locked(prompts: PromptRepository, prompt_id: uuid.UUID) -> Prompt:
        prompt = await prompts.lock(prompt_id)
        if prompt is None:
            raise PromptNotFoundError(f"Prompt '{prompt_id}' does not exist.")
        return prompt

    @staticmethod
    async def _publishable(session: AsyncSession, team_id: uuid.UUID) -> TeamConfig:
        teams = TeamRepository(session)
        team = await touch_team(teams, team_id)
        return await current_config(teams, team)
