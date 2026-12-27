"""The provider client over real sockets: the other tests replace the transport."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable

import pytest
from pydantic import SecretStr

from tomato_common.projection import DeploymentConfig, ProviderConfig
from tomato_gateway.providers.base import ErrorClass, ProviderAdapter, ProviderError
from tomato_gateway.providers.registry import ProviderRegistry
from tomato_gateway.schemas import ChatCompletionRequest
from tomato_gateway.settings import GatewaySettings

HEAD = b"HTTP/1.1 200 OK\r\ncontent-type: text/event-stream\r\ntransfer-encoding: chunked\r\n\r\n"
END = b"0\r\n\r\n"

type Answer = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]


def http_chunk(data: bytes) -> bytes:
    return f"{len(data):x}\r\n".encode() + data + b"\r\n"


def content_event(text: str) -> bytes:
    return f'data: {{"choices": [{{"index": 0, "delta": {{"content": "{text}"}}}}]}}\n\n'.encode()


class FakeProvider:
    """A provider on a local port; `answer` writes the response to each request."""

    def __init__(self) -> None:
        self.answer: Answer | None = None
        self.connections = 0
        self.closed = asyncio.Event()
        self.url = ""

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        assert self.answer is not None
        try:
            while True:
                head = (await reader.readuntil(b"\r\n\r\n")).lower()
                length = int(head.split(b"content-length:")[1].split(b"\r\n")[0])
                await reader.readexactly(length)
                await self.answer(reader, writer)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()
            self.closed.set()


@pytest.fixture
async def provider() -> AsyncIterator[FakeProvider]:
    fake = FakeProvider()
    server = await asyncio.start_server(fake.handle, "127.0.0.1", 0)
    fake.url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1"
    yield fake
    server.close()


@pytest.fixture
async def adapter(provider: FakeProvider) -> AsyncIterator[ProviderAdapter]:
    registry = ProviderRegistry(
        GatewaySettings.model_construct(
            provider_api_keys={"openai": SecretStr("key")},
            provider_connect_timeout_s=1.0,
            provider_max_connections=2,
            stream_idle_timeout_s=5.0,
        )
    )
    yield registry.adapter_for(
        ProviderConfig(name="openai", adapter="openai_compatible", base_url=provider.url)
    )
    await registry.aclose()


async def _texts(
    adapter: ProviderAdapter,
    request: ChatCompletionRequest,
    deployment: DeploymentConfig,
    read_timeout_s: float = 5.0,
) -> list[str]:
    stream = adapter.stream(request, deployment, read_timeout_s=read_timeout_s)
    return [chunk["choices"][0]["delta"]["content"] async for chunk in stream]


async def test_streams_arrive_whole_and_share_one_connection(
    provider: FakeProvider,
    adapter: ProviderAdapter,
    make_deployment: Callable[..., DeploymentConfig],
    make_request: Callable[..., ChatCompletionRequest],
) -> None:
    event = content_event("₹249")
    # Cut in the middle of the three-byte rupee sign.
    cut = event.index("₹".encode()) + 1

    async def answer(_: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(HEAD + http_chunk(event[:cut]))
        await writer.drain()
        await asyncio.sleep(0.02)
        writer.write(http_chunk(event[cut:]) + http_chunk(b"data: [DONE]\n\n") + END)

    provider.answer = answer
    for _ in range(3):
        assert await _texts(adapter, make_request(stream=True), make_deployment()) == ["₹249"]
    assert provider.connections == 1


async def test_a_connection_cut_mid_stream_is_a_retryable_error(
    provider: FakeProvider,
    adapter: ProviderAdapter,
    make_deployment: Callable[..., DeploymentConfig],
    make_request: Callable[..., ChatCompletionRequest],
) -> None:
    async def answer(_: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(HEAD + http_chunk(content_event("Hel")))
        await writer.drain()
        writer.close()

    provider.answer = answer
    with pytest.raises(ProviderError) as caught:
        await _texts(adapter, make_request(stream=True), make_deployment())
    assert caught.value.error_class is ErrorClass.RETRYABLE
    assert not caught.value.timed_out


async def test_a_silent_stream_times_out(
    provider: FakeProvider,
    adapter: ProviderAdapter,
    make_deployment: Callable[..., DeploymentConfig],
    make_request: Callable[..., ChatCompletionRequest],
) -> None:
    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(HEAD + http_chunk(content_event("Hel")))
        await writer.drain()
        await reader.read()

    provider.answer = answer
    with pytest.raises(ProviderError) as caught:
        await _texts(adapter, make_request(stream=True), make_deployment(), read_timeout_s=0.1)
    assert caught.value.error_class is ErrorClass.RETRYABLE
    assert caught.value.timed_out


async def test_closing_a_stream_early_hangs_up_on_the_provider(
    provider: FakeProvider,
    adapter: ProviderAdapter,
    make_deployment: Callable[..., DeploymentConfig],
    make_request: Callable[..., ChatCompletionRequest],
) -> None:
    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(HEAD + http_chunk(content_event("Hel")))
        await writer.drain()
        await reader.read()

    provider.answer = answer
    stream = adapter.stream(make_request(stream=True), make_deployment())
    await anext(stream)
    await stream.aclose()
    # A provider that keeps generating for nobody still charges for it.
    await asyncio.wait_for(provider.closed.wait(), 2)


async def test_waiting_too_long_for_a_free_connection_is_a_retryable_error(
    provider: FakeProvider,
    adapter: ProviderAdapter,
    make_deployment: Callable[..., DeploymentConfig],
    make_request: Callable[..., ChatCompletionRequest],
) -> None:
    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(HEAD + http_chunk(content_event("Hel")))
        await writer.drain()
        await reader.read()

    provider.answer = answer
    open_streams = [adapter.stream(make_request(stream=True), make_deployment()) for _ in range(2)]
    for stream in open_streams:
        await anext(stream)
    with pytest.raises(ProviderError) as caught:
        await _texts(adapter, make_request(stream=True), make_deployment())
    assert caught.value.error_class is ErrorClass.RETRYABLE
    for stream in open_streams:
        await stream.aclose()
