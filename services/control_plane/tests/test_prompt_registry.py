import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import httpx
import orjson
import pytest
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from tomato_common.api_keys import ApiKeyVerifier
from tomato_common.projection import CatalogConfig, TeamConfig, team_config_key
from tomato_control.main import build_control_plane, create_app
from tomato_control.prompt_registry import (
    InvalidPromptError,
    PromptVersionDraft,
    check_version,
)
from tomato_control.settings import ControlPlaneSettings

pytestmark = pytest.mark.integration

ADMIN_TOKEN = "a" * 40
AUTH = {"Authorization": f"Bearer {ADMIN_TOKEN}"}
GREETING = {
    "messages": [
        {"role": "system", "content": "You are a support agent for {{brand}}."},
        {"role": "user", "content": "Order {{order_id}}: {{question}}"},
    ],
    "variables_schema": {
        "type": "object",
        "properties": {
            "brand": {"type": "string"},
            "order_id": {"type": "integer"},
            "question": {"type": "string", "maxLength": 500},
        },
    },
    "temperature": 0.2,
}


def _second_version() -> dict[str, Any]:
    body = orjson.loads(orjson.dumps(GREETING))
    body["messages"][0]["content"] = "You are a friendly agent for {{brand}}. Be brief."
    return dict(body)


@pytest.fixture
def admin_settings(settings: ControlPlaneSettings) -> ControlPlaneSettings:
    return settings.model_copy(update={"admin_token": SecretStr(ADMIN_TOKEN)})


@pytest.fixture
async def admin(
    admin_settings: ControlPlaneSettings,
    engine: AsyncEngine,
    redis: Redis,
    seed_catalog: Callable[[], Awaitable[CatalogConfig]],
) -> AsyncIterator[httpx.AsyncClient]:
    await seed_catalog()
    app = create_app(admin_settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://control") as http:
            yield http


@pytest.fixture
async def team_id(admin: httpx.AsyncClient, signing_keys: tuple[str, str]) -> uuid.UUID:
    response = await admin.post("/api/eval/team", json={})
    claims = ApiKeyVerifier({"k1": signing_keys[1]}, "tomato-control-plane").verify(
        response.json()["api_key"]
    )
    return uuid.UUID(claims.team_id)


async def _prompt(admin: httpx.AsyncClient, team_id: uuid.UUID, name: str = "greeting") -> str:
    response = await admin.post(
        f"/api/v1/teams/{team_id}/prompts", json={"name": name}, headers=AUTH
    )
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


async def _projected(redis: Redis, team_id: uuid.UUID) -> TeamConfig:
    raw = await redis.get(team_config_key(str(team_id)))
    assert raw is not None
    return TeamConfig.model_validate_json(raw)


async def test_admin_api_refuses_missing_and_wrong_tokens(admin: httpx.AsyncClient) -> None:
    missing = await admin.get("/api/v1/whoami")
    wrong = await admin.get("/api/v1/whoami", headers={"Authorization": "Bearer " + "b" * 40})
    right = await admin.get("/api/v1/whoami", headers=AUTH)

    assert missing.status_code == wrong.status_code == 401
    assert missing.json()["error"]["code"] == "invalid_admin_token"
    assert missing.headers["www-authenticate"] == "Bearer"
    assert right.json() == {"actor": "admin"}


async def test_admin_api_is_absent_without_a_token(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/v1/whoami", headers=AUTH)

    assert response.status_code == 404


async def test_version_promote_and_rollback_republish_and_are_audited(
    admin: httpx.AsyncClient, redis: Redis, team_id: uuid.UUID
) -> None:
    prompt_id = await _prompt(admin, team_id)
    first = await admin.post(f"/api/v1/prompts/{prompt_id}/versions", json=GREETING, headers=AUTH)
    second = await admin.post(
        f"/api/v1/prompts/{prompt_id}/versions", json=_second_version(), headers=AUTH
    )
    assert (first.status_code, second.status_code) == (201, 201)
    before = await _projected(redis, team_id)

    promoted = await admin.put(
        f"/api/v1/prompts/{prompt_id}/labels/production", json={"version": 2}, headers=AUTH
    )
    after_promote = await _projected(redis, team_id)
    rolled_back = await admin.put(
        f"/api/v1/prompts/{prompt_id}/labels/production", json={"version": 1}, headers=AUTH
    )
    after_rollback = await _projected(redis, team_id)

    assert promoted.json()["labels"] == {"production": 2}
    assert rolled_back.json()["labels"] == {"production": 1}
    assert before.prompts["greeting"].labels == {}
    assert after_promote.prompts["greeting"].labels == {"production": 2}
    assert after_rollback.prompts["greeting"].labels == {"production": 1}
    assert before.version < after_promote.version < after_rollback.version
    served = after_promote.prompts["greeting"].versions[2]
    assert served.messages[0].content.startswith("You are a friendly agent")
    assert served.variables_schema["additionalProperties"] is False
    assert served.variables_schema["required"] == ["brand", "order_id", "question"]
    assert served.temperature == 0.2

    audit = (await admin.get("/api/v1/audit", headers=AUTH)).json()["entries"]
    assert [entry["action"] for entry in audit] == [
        "prompt.label.set",
        "prompt.label.set",
        "prompt.version.create",
        "prompt.version.create",
        "prompt.create",
        "team.create",
    ]
    assert audit[-1]["actor"] == "test-hook"
    assert audit[0]["details"] == {"label": "production", "from_version": 2, "to_version": 1}
    assert audit[1]["details"]["from_version"] is None


async def test_audit_pages_from_newest_to_oldest(
    admin: httpx.AsyncClient, team_id: uuid.UUID
) -> None:
    for name in ("a-one", "a-two", "a-three"):
        await _prompt(admin, team_id, name)

    first = (await admin.get("/api/v1/audit?limit=2", headers=AUTH)).json()
    rest = (
        await admin.get(f"/api/v1/audit?limit=2&before={first['next_before']}", headers=AUTH)
    ).json()

    last = (
        await admin.get(f"/api/v1/audit?limit=2&before={rest['next_before']}", headers=AUTH)
    ).json()

    entries = first["entries"] + rest["entries"]
    assert [entry["details"]["name"] for entry in entries[:3]] == ["a-three", "a-two", "a-one"]
    assert entries[3]["action"] == "team.create"
    assert (last["entries"], last["next_before"]) == ([], None)


async def test_concurrent_new_versions_get_consecutive_numbers(
    admin: httpx.AsyncClient, team_id: uuid.UUID
) -> None:
    prompt_id = await _prompt(admin, team_id)

    async def add(index: int) -> int:
        body = {"messages": [{"role": "system", "content": f"Variant {index}."}]}
        response = await admin.post(
            f"/api/v1/prompts/{prompt_id}/versions", json=body, headers=AUTH
        )
        assert response.status_code == 201, response.text
        return int(response.json()["latest_version"])

    await asyncio.gather(*(add(index) for index in range(10)))

    detail = (await admin.get(f"/api/v1/prompts/{prompt_id}", headers=AUTH)).json()
    assert [version["version"] for version in detail["versions"]] == list(range(1, 11))


async def test_stored_versions_cannot_be_changed(
    admin: httpx.AsyncClient, engine: AsyncEngine, team_id: uuid.UUID
) -> None:
    prompt_id = await _prompt(admin, team_id)
    await admin.post(f"/api/v1/prompts/{prompt_id}/versions", json=GREETING, headers=AUTH)

    with pytest.raises(DBAPIError, match="prompt versions are immutable"):
        async with engine.begin() as connection:
            await connection.execute(text("UPDATE prompt_versions SET temperature = 1.5"))


async def test_identical_new_version_is_refused(
    admin: httpx.AsyncClient, team_id: uuid.UUID
) -> None:
    prompt_id = await _prompt(admin, team_id)
    await admin.post(f"/api/v1/prompts/{prompt_id}/versions", json=GREETING, headers=AUTH)

    again = await admin.post(f"/api/v1/prompts/{prompt_id}/versions", json=GREETING, headers=AUTH)

    assert again.status_code == 409
    assert again.json()["error"]["code"] == "prompt_version_unchanged"


async def test_prompt_errors_map_to_their_statuses(
    admin: httpx.AsyncClient, team_id: uuid.UUID
) -> None:
    prompt_id = await _prompt(admin, team_id)
    duplicate = await admin.post(
        f"/api/v1/teams/{team_id}/prompts", json={"name": "greeting"}, headers=AUTH
    )
    bad_name = await admin.post(
        f"/api/v1/teams/{team_id}/prompts", json={"name": "Greeting!"}, headers=AUTH
    )
    no_team = await admin.post(
        f"/api/v1/teams/{uuid.uuid4()}/prompts", json={"name": "x"}, headers=AUTH
    )
    no_prompt = await admin.get(f"/api/v1/prompts/{uuid.uuid4()}", headers=AUTH)
    no_version = await admin.put(
        f"/api/v1/prompts/{prompt_id}/labels/production", json={"version": 3}, headers=AUTH
    )
    bad_label = await admin.put(
        f"/api/v1/prompts/{prompt_id}/labels/Prod", json={"version": 1}, headers=AUTH
    )
    bad_body = await admin.post(
        f"/api/v1/prompts/{prompt_id}/versions", json={"messages": []}, headers=AUTH
    )

    assert [
        (r.status_code, r.json()["error"]["code"])
        for r in (duplicate, bad_name, no_team, no_prompt, no_version, bad_label, bad_body)
    ] == [
        (409, "prompt_exists"),
        (422, "invalid_prompt"),
        (404, "team_not_found"),
        (404, "prompt_not_found"),
        (404, "prompt_version_not_found"),
        (422, "invalid_prompt"),
        (422, "invalid_request"),
    ]
    assert bad_body.json()["error"]["param"] == "messages"


async def test_list_shows_latest_version_and_labels(
    admin: httpx.AsyncClient, team_id: uuid.UUID
) -> None:
    prompt_id = await _prompt(admin, team_id, "b-prompt")
    await _prompt(admin, team_id, "a-prompt")
    await admin.post(f"/api/v1/prompts/{prompt_id}/versions", json=GREETING, headers=AUTH)
    await admin.put(
        f"/api/v1/prompts/{prompt_id}/labels/staging", json={"version": 1}, headers=AUTH
    )

    listed = (await admin.get(f"/api/v1/teams/{team_id}/prompts", headers=AUTH)).json()

    assert [(p["name"], p["latest_version"], p["labels"]) for p in listed["prompts"]] == [
        ("a-prompt", None, {}),
        ("b-prompt", 1, {"staging": 1}),
    ]


async def test_later_team_changes_keep_the_prompts_projected(
    admin: httpx.AsyncClient,
    admin_settings: ControlPlaneSettings,
    redis: Redis,
    team_id: uuid.UUID,
) -> None:
    prompt_id = await _prompt(admin, team_id)
    await admin.post(f"/api/v1/prompts/{prompt_id}/versions", json=GREETING, headers=AUTH)
    plane = build_control_plane(admin_settings)
    try:
        await plane.teams.set_blocked_topics("test", team_id, ["politics"])
        await plane.teams.publish_all()
    finally:
        await plane.redis.aclose()
        await plane.engine.dispose()

    projected = await _projected(redis, team_id)
    assert list(projected.prompts["greeting"].versions) == [1]
    assert projected.blocked_topics == ("politics",)


def _draft(**overrides: Any) -> PromptVersionDraft:
    return PromptVersionDraft.model_validate({**GREETING, **overrides})


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        (
            {"messages": [{"role": "user", "content": "Hi {{name}} and {{brand}}"}]},
            "Placeholders without a variable definition: ['name']",
        ),
        (
            {"messages": [{"role": "user", "content": "No placeholders here"}]},
            "Variables not used by any message",
        ),
        ({"variables_schema": {"type": "array"}}, "must describe a JSON object"),
        (
            {
                "variables_schema": {
                    "type": "object",
                    "properties": {"brand": {"$ref": "https://example.com/s.json"}},
                }
            },
            "local $ref",
        ),
        (
            {
                "messages": [{"role": "user", "content": "{{brand}}"}],
                "variables_schema": {"properties": {"brand": {"type": "no-such-type"}}},
            },
            "not a valid JSON Schema",
        ),
        (
            {"messages": [{"role": "user", "content": "x" * 40_000}], "variables_schema": {}},
            "at most 32000 bytes",
        ),
    ],
)
def test_invalid_versions_are_refused(overrides: dict[str, Any], message: str) -> None:
    with pytest.raises(InvalidPromptError, match=message.replace("[", r"\[").replace("$", r"\$")):
        check_version(_draft(**overrides))


def test_checked_version_closes_the_schema_and_hash_ignores_key_order() -> None:
    reordered = {
        "temperature": 0.2,
        "variables_schema": {
            "properties": dict(reversed(GREETING["variables_schema"]["properties"].items())),
            "type": "object",
        },
        "messages": GREETING["messages"],
    }

    checked = check_version(_draft())

    assert checked.variables_schema["required"] == ["brand", "order_id", "question"]
    assert checked.variables_schema["additionalProperties"] is False
    assert check_version(PromptVersionDraft.model_validate(reordered)).content_hash == (
        checked.content_hash
    )


@pytest.mark.parametrize(
    ("response_format", "message"),
    [
        ({"type": "text"}, "must be 'json_object' or 'json_schema'"),
        ({"type": "json_schema", "json_schema": {"name": "x"}}, "schema must be a JSON object"),
        (
            {"type": "json_schema", "json_schema": {"schema": {"type": "nope"}}},
            "not a valid JSON Schema",
        ),
    ],
)
def test_broken_answer_formats_are_refused_at_save_time(
    response_format: dict[str, Any], message: str
) -> None:
    with pytest.raises(InvalidPromptError, match=message):
        check_version(_draft(response_format=response_format))


def test_answer_format_is_part_of_the_content() -> None:
    plain = check_version(_draft())
    with_json = check_version(_draft(response_format={"type": "json_object"}))

    assert with_json.response_format == {"type": "json_object"}
    assert with_json.content_hash != plain.content_hash
