"""Client of the embedding server (Text Embeddings Inference), and how alike two texts are."""

import base64
import math
from array import array
from operator import mul
from typing import Self

import httpx
from prometheus_client import Histogram
from pydantic import TypeAdapter, ValidationError

# e5 models expect this prefix on every text that is compared with others of its kind.
_E5_PREFIX = "query: "
_MAX_CONNECTIONS = 20
_VECTORS = TypeAdapter(list[list[float]])

EMBEDDING_SECONDS = Histogram(
    "cache_embedding_seconds",
    "Time the embedding server takes for one question.",
    buckets=(0.0025, 0.005, 0.01, 0.02, 0.03, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0),
)


class EmbeddingError(Exception):
    """The embedding server gave no usable vector."""


class Embedding:
    """The direction of a text's vector: always of length 1."""

    __slots__ = ("_values",)

    def __init__(self, values: array[float]) -> None:
        self._values = values

    @classmethod
    def from_values(cls, values: list[float]) -> Self:
        length = math.hypot(*values)
        if not (math.isfinite(length) and length > 0):
            raise EmbeddingError("the vector has no direction")
        return cls(array("f", [value / length for value in values]))

    def encode(self) -> str:
        return base64.b64encode(self._values.tobytes()).decode()

    @classmethod
    def decode(cls, text: str) -> Self:
        values = array("f")
        values.frombytes(base64.b64decode(text, validate=True))
        return cls(values)

    def similarity(self, other: "Embedding") -> float:
        """Cosine similarity, 0 to 1. Vectors of different models are not alike at all."""
        if len(self._values) != len(other._values):
            return 0.0
        return min(1.0, max(0.0, sum(map(mul, self._values, other._values))))


class EmbeddingClient:
    def __init__(self, base_url: str) -> None:
        self._http = httpx.AsyncClient(
            base_url=base_url, limits=httpx.Limits(max_connections=_MAX_CONNECTIONS)
        )

    async def embed(self, text: str, *, timeout_s: float) -> Embedding:
        try:
            with EMBEDDING_SECONDS.time():
                response = await self._http.post(
                    "/embed",
                    # The model reads the first 512 tokens; the telling words cover the rest.
                    json={"inputs": [_E5_PREFIX + text], "truncate": True},
                    timeout=timeout_s,
                )
            response.raise_for_status()
            (values,) = _VECTORS.validate_json(response.content)
        except (httpx.HTTPError, ValidationError, ValueError) as exc:
            # The type only: a validation error quotes the reply, an HTTP error the address.
            raise EmbeddingError(type(exc).__name__) from exc
        return Embedding.from_values(values)

    async def aclose(self) -> None:
        await self._http.aclose()
