"""Server-side embedding adapter over an OpenAI-compatible HTTP endpoint.

The adapter never invents vectors: every batch either comes back fully
validated (index, model and dimensions checked locally) or the call fails
with a controlled :class:`EmbeddingError` whose message carries only a
category and a controlled code.

Calls are performed by an internal :class:`httpx.AsyncClient` so that one
overall deadline (:func:`asyncio.timeout`) covers *all* batches of a single
``embed`` request.  The synchronous ``embed`` entry point is a thin wrapper
for callers that have no running loop; asynchronous callers must use
``embed_async``.
"""

import asyncio
import json
import math
import time

import httpx

MAX_BATCH_SIZE = 32
MAX_TEXTS = 128
MAX_TOTAL_CHARS = 200000
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_FLOAT32 = 3.4028234663852886e38
MAX_DIMENSIONS = 2000


class EmbeddingError(Exception):
    """Controlled failure: ``kind`` is a category, ``code`` is a stable token.

    The message intentionally never contains secrets, inputs or provider
    bodies so it is safe to log and surface.
    """

    def __init__(self, kind: str, code: str, message: str):
        super().__init__(f"{kind}: {code}")
        self.kind = kind
        self.code = code
        self.message = message


class OpenAICompatibleEmbedding:
    """Embedding protocol: ``model``, ``revision``, ``dimensions``, ``embed``."""

    def __init__(self, settings, *, transport=None):
        self.model = settings.embedding_model
        self.revision = settings.embedding_revision
        self.dimensions = settings.embedding_dimensions
        self._provider = settings.embedding_provider
        self._base = settings.embedding_api_base
        self._api_key = settings.embedding_api_key.get_secret_value()
        self._timeout = settings.embedding_timeout_seconds
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    # -- lifecycle -------------------------------------------------------

    def _client_or_create(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(
                    self._timeout, connect=self._timeout, read=self._timeout
                ),
                follow_redirects=False,
                trust_env=False,
                transport=self._transport,
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            client, self._client = self._client, None
            await client.aclose()

    def close(self) -> None:
        """Synchronous close; refused inside a running loop (use ``aclose``)."""
        if self._client is None:
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            asyncio.run(self.aclose())
            return
        raise EmbeddingError(
            "configuration",
            "event_loop_running",
            "close() cannot be used inside an event loop; use aclose()",
        )

    def __enter__(self) -> "OpenAICompatibleEmbedding":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    async def __aenter__(self) -> "OpenAICompatibleEmbedding":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.aclose()

    # -- public API ------------------------------------------------------

    def _check_enabled(self) -> None:
        if self._provider == "disabled":
            raise EmbeddingError(
                "configuration",
                "provider_disabled",
                "Embedding provider is disabled",
            )
        if (
            not self._base
            or not self._api_key
            or not self.model.strip()
            or not self.revision.strip()
            or self.dimensions is None
        ):
            raise EmbeddingError(
                "configuration",
                "provider_unconfigured",
                "Embedding provider is unconfigured",
            )

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Synchronous entry point; refused inside a running event loop."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            raise EmbeddingError(
                "configuration",
                "event_loop_running",
                "embed() cannot be used inside an event loop; use embed_async()",
            )
        return asyncio.run(self.embed_async(texts))

    async def embed_async(self, texts: list[str]) -> list[list[float]]:
        self._check_enabled()
        self._validate_input(texts)
        self._check_dimensions_protocol()
        deadline = time.monotonic() + self._timeout
        try:
            async with asyncio.timeout(self._timeout):
                return await self._call(texts, deadline)
        except TimeoutError:
            raise EmbeddingError(
                "timeout", "call_deadline", "Embedding call timed out"
            ) from None

    async def _call(self, texts, deadline: float) -> list[list[float]]:
        # One client per call: all batches share it, and it is closed again
        # (success, failure or cancellation) so no connection is reused across
        # event loops by a later synchronous ``embed`` call.
        client = self._client_or_create()
        vectors: list[list[float]] = []
        try:
            for start in range(0, len(texts), MAX_BATCH_SIZE):
                batch = texts[start : start + MAX_BATCH_SIZE]
                vectors.extend(await self._embed_batch(client, batch, deadline))
        finally:
            await self.aclose()
        return vectors

    # -- validation ------------------------------------------------------

    def _check_dimensions_protocol(self) -> None:
        dimensions = self.dimensions
        if type(dimensions) is not int or not 1 <= dimensions <= MAX_DIMENSIONS:
            raise EmbeddingError(
                "configuration",
                "dimensions_unconfigured",
                "Embedding dimensions must be fixed in 1..2000",
            )

    def _validate_input(self, texts) -> None:
        if not isinstance(texts, list) or not texts:
            raise EmbeddingError(
                "input", "empty_input", "Texts must be a non-empty list"
            )
        if len(texts) > MAX_TEXTS:
            raise EmbeddingError("input", "too_many_texts", "Too many texts")
        total = 0
        for text in texts:
            if not isinstance(text, str) or not text:
                raise EmbeddingError(
                    "input", "invalid_text", "Each text must be a non-empty string"
                )
            total += len(text)
        if total > MAX_TOTAL_CHARS:
            raise EmbeddingError("input", "too_many_chars", "Total input too large")

    def _check_dimension(self, vector, size: int) -> list[float]:
        if not isinstance(self.dimensions, int) or size != self.dimensions:
            raise EmbeddingError(
                "response", "dimension_mismatch", "Embedding dimension mismatch"
            )
        if size <= 0 or size > MAX_DIMENSIONS:
            raise EmbeddingError(
                "response", "dimension_invalid", "Embedding dimension unsupported"
            )
        values: list[float] = []
        nonzero = False
        for value in vector:
            if type(value) not in (float, int):
                raise EmbeddingError(
                    "response", "invalid_value", "Embedding value is not finite"
                )
            try:
                finite = math.isfinite(value)
            except (OverflowError, TypeError, ValueError):
                # e.g. an integer too large to convert to a float.
                raise EmbeddingError(
                    "response",
                    "unsupported_float",
                    "Embedding value out of float32 range",
                ) from None
            if not finite:
                raise EmbeddingError(
                    "response", "invalid_value", "Embedding value is not finite"
                )
            if abs(value) > MAX_FLOAT32:
                raise EmbeddingError(
                    "response",
                    "unsupported_float",
                    "Embedding value out of float32 range",
                )
            value = float(value)
            if value != 0.0:
                nonzero = True
            values.append(value)
        if not nonzero:
            raise EmbeddingError("response", "zero_vector", "Embedding is all zeros")
        return values

    def _parse(self, body: bytes, batch_size: int) -> list[list[float]]:
        try:
            payload = json.loads(body)
        except (ValueError, UnicodeDecodeError, RecursionError):
            raise EmbeddingError(
                "response", "invalid_json", "Invalid JSON body"
            ) from None
        if not isinstance(payload, dict):
            raise EmbeddingError("response", "invalid_json", "Invalid JSON body")
        if payload.get("model") != self.model:
            raise EmbeddingError(
                "response", "model_mismatch", "Unexpected response model"
            )
        data = payload.get("data")
        if not isinstance(data, list) or len(data) != batch_size:
            raise EmbeddingError(
                "response", "index_mismatch", "Unexpected data length"
            )
        ordered: list[list[float] | None] = [None] * batch_size
        for item in data:
            if not isinstance(item, dict):
                raise EmbeddingError(
                    "response", "invalid_item", "Invalid embedding item"
                )
            index = item.get("index")
            if type(index) is not int:
                raise EmbeddingError(
                    "response", "invalid_index", "Invalid embedding index"
                )
            if index < 0 or index >= batch_size or ordered[index] is not None:
                raise EmbeddingError(
                    "response", "invalid_index", "Invalid embedding index"
                )
            vector = item.get("embedding")
            if not isinstance(vector, list):
                raise EmbeddingError(
                    "response", "invalid_value", "Invalid embedding value"
                )
            ordered[index] = self._check_dimension(vector, len(vector))
        if any(vector is None for vector in ordered):
            raise EmbeddingError(
                "response", "index_mismatch", "Invalid embedding index"
            )
        return ordered  # type: ignore[return-value]

    # -- transport -------------------------------------------------------

    def _remaining(self, deadline: float) -> float:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise EmbeddingError("timeout", "call_deadline", "Embedding call timed out")
        return remaining

    async def _embed_batch(
        self, client: httpx.AsyncClient, batch: list[str], deadline: float
    ) -> list[list[float]]:
        budget = self._remaining(deadline)
        timeout = httpx.Timeout(
            min(self._timeout, budget),
            connect=min(self._timeout, budget),
            read=min(self._timeout, budget),
        )
        try:
            async with client.stream(
                "POST",
                self._base.rstrip("/") + "/embeddings",
                headers={"Authorization": f"Bearer {self._api_key}"},
                json={
                    "model": self.model,
                    "input": batch,
                    "encoding_format": "float",
                },
                timeout=timeout,
            ) as response:
                # Redirects are never followed, so a 3xx arrives here as-is.
                if 300 <= response.status_code < 400 or response.is_redirect:
                    raise EmbeddingError(
                        "http", "unexpected_redirect", "Embedding provider redirected"
                    )
                if response.status_code != 200:
                    raise EmbeddingError(
                        "http",
                        "unexpected_status",
                        "Embedding provider rejected the request",
                    )
                body = bytearray()
                remaining = self._remaining(deadline)
                async with asyncio.timeout(remaining):
                    async for chunk in response.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > MAX_RESPONSE_BYTES:
                            raise EmbeddingError(
                                "response",
                                "body_too_large",
                                "Embedding response too large",
                            )
                        self._remaining(deadline)
        except EmbeddingError:
            raise
        except TimeoutError:
            raise EmbeddingError(
                "timeout", "request_timeout", "Embedding call timed out"
            ) from None
        except httpx.TimeoutException:
            raise EmbeddingError(
                "timeout", "request_timeout", "Embedding call timed out"
            ) from None
        except httpx.HTTPError:
            raise EmbeddingError(
                "transport", "request_failed", "Embedding transport failed"
            ) from None
        return self._parse(bytes(body), len(batch))
