from collections.abc import AsyncIterator

import httpx
import orjson
import pytest
import respx

from tomato_gateway.embeddings import Embedding, EmbeddingClient, EmbeddingError

URL = "http://tei.test/embed"


@pytest.fixture
async def client() -> AsyncIterator[EmbeddingClient]:
    embeddings = EmbeddingClient("http://tei.test")
    yield embeddings
    await embeddings.aclose()


@respx.mock
async def test_question_is_sent_with_the_model_prefix(client: EmbeddingClient) -> None:
    route = respx.post(URL).mock(return_value=httpx.Response(200, json=[[3.0, 4.0]]))

    embedding = await client.embed("Where is my order?", timeout_s=1)

    assert orjson.loads(route.calls.last.request.content) == {
        "inputs": ["query: Where is my order?"],
        "truncate": True,
    }
    assert embedding.similarity(Embedding.from_values([3.0, 4.0])) == pytest.approx(1)


@respx.mock
@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(500),
        httpx.Response(429, json={"error": "overloaded"}),
        httpx.Response(200, content=b"not json"),
        httpx.Response(200, json=[]),
        httpx.Response(200, json=[[1.0], [2.0]]),
        httpx.Response(200, json=[[]]),
        httpx.Response(200, json=[[0.0, 0.0]]),
    ],
    ids=["500", "429", "not-json", "none", "two", "empty", "zero"],
)
async def test_unusable_reply_is_an_embedding_error(
    client: EmbeddingClient, reply: httpx.Response
) -> None:
    respx.post(URL).mock(return_value=reply)

    with pytest.raises(EmbeddingError):
        await client.embed("hi", timeout_s=1)


@respx.mock
@pytest.mark.parametrize("failure", [httpx.ConnectError("down"), httpx.ReadTimeout("slow")])
async def test_unreachable_or_slow_server_is_an_embedding_error(
    client: EmbeddingClient, failure: httpx.HTTPError
) -> None:
    respx.post(URL).mock(side_effect=failure)

    with pytest.raises(EmbeddingError):
        await client.embed("hi", timeout_s=1)


def test_similarity_is_the_cosine_whatever_the_length() -> None:
    east = Embedding.from_values([2.0, 0.0])

    assert east.similarity(Embedding.from_values([5.0, 0.0])) == pytest.approx(1)
    assert east.similarity(Embedding.from_values([3.0, 4.0])) == pytest.approx(0.6)
    assert east.similarity(Embedding.from_values([-1.0, 0.0])) == 0


def test_vectors_of_different_models_are_not_alike() -> None:
    assert Embedding.from_values([1.0]).similarity(Embedding.from_values([1.0, 0.0])) == 0


def test_embedding_survives_encoding() -> None:
    embedding = Embedding.from_values([0.6, 0.8])

    assert Embedding.decode(embedding.encode()).similarity(embedding) == pytest.approx(1)
