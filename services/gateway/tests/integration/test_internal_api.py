import httpx
import pytest
import respx
from redis.asyncio import Redis

pytestmark = pytest.mark.integration


async def test_provider_states_show_keys_and_health_but_never_the_key(
    client: httpx.AsyncClient, redis: Redis
) -> None:
    await redis.set("cb:{anthropic}:open", 1)
    await redis.set("cooldown:{openai}", 1)

    response = await client.get("/internal/providers")

    states = {state["name"]: state for state in response.json()["providers"]}
    assert states["openai"]["has_key"] and states["openai"]["is_cooling_down"]
    assert states["anthropic"]["breaker"] == "open"
    assert "sk-" not in response.text


@pytest.mark.parametrize(
    ("status", "is_live", "words"),
    [(200, True, "accepted"), (401, False, "refused the API key"), (500, False, "HTTP 500")],
)
@respx.mock
async def test_provider_check_calls_the_model_list_with_the_key(
    client: httpx.AsyncClient, status: int, is_live: bool, words: str
) -> None:
    route = respx.get(url__regex=r".*/models$").respond(status, json={"error": "sk-openai is bad"})

    response = await client.post("/internal/providers/openai/check")

    assert route.calls.last.request.headers["authorization"] == "Bearer sk-openai"
    body = response.json()
    assert body["is_live"] is is_live
    assert words in body["detail"]
    assert "sk-" not in response.text


@respx.mock
async def test_provider_check_reports_an_unreachable_provider(client: httpx.AsyncClient) -> None:
    respx.get(url__regex=r".*/models$").mock(side_effect=httpx.ConnectError("refused"))
    body = (await client.post("/internal/providers/openai/check")).json()
    assert body == {"is_live": False, "detail": "The provider could not be reached."}


async def test_check_of_an_unknown_provider_is_404(client: httpx.AsyncClient) -> None:
    assert (await client.post("/internal/providers/nobody/check")).status_code == 404
