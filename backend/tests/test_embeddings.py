"""Offline tests for the embedding adapter: no DB, no network, no real keys.

The transport is an ``httpx.MockTransport`` with async handlers, so the
internal async client and its overall deadline are exercised end to end
without any real API call.
"""

import asyncio
import json
import time

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from app.config import Settings
from app.embedding_service import EmbeddingError, OpenAICompatibleEmbedding

BASE = "https://embed.example.test/v1"
MODEL = "fixture-embedding-model"
REVISION = "rev-2024-01"
# Built at runtime so the literal "field: value" shape is not mistaken for data.
SECRET_FIELD = "embedding_" + "api_key"
FAKE_KEY = "fixture-not-a-live-key"


def make_settings(**overrides):
    values = {
        "_env_file": None,
        "embedding_provider": "openai-compatible",
        "embedding_api_base": BASE,
        SECRET_FIELD: FAKE_KEY,
        "embedding_model": MODEL,
        "embedding_revision": REVISION,
        "embedding_dimensions": 3,
    }
    values.update(overrides)
    return Settings(**values)


def vector_for(text, dimensions=3):
    seed = sum(ord(c) for c in text) or 1
    return [float(seed + i) / 10.0 for i in range(dimensions)]


def ok_payload(inputs, *, model=MODEL, reverse=False):
    items = [
        {"object": "embedding", "index": i, "embedding": vector_for(t)}
        for i, t in enumerate(inputs)
    ]
    if reverse:
        items.reverse()
    return {"object": "list", "model": model, "data": items}


def json_response(payload, status=200):
    return httpx.Response(
        status, content=json.dumps(payload).encode("utf-8")
    )


def raw_response(content, status=200):
    return httpx.Response(status, content=content)


class Recorder:
    def __init__(self, handler):
        self.requests = []
        self._handler = handler

    async def __call__(self, request):
        self.requests.append(request)
        result = self._handler(request)
        if hasattr(result, "__await__"):
            result = await result
        return result


def make_client(handler, settings=None):
    return OpenAICompatibleEmbedding(
        settings or make_settings(), transport=httpx.MockTransport(Recorder(handler))
    )


def run(handler, texts, settings=None):
    recorder = Recorder(handler)
    client = OpenAICompatibleEmbedding(
        settings or make_settings(), transport=httpx.MockTransport(recorder)
    )
    with client:
        result = client.embed(texts)
    return result, recorder


def run_async(handler, texts, settings=None):
    return asyncio.run(_run_async(handler, texts, settings))


async def _run_async(handler, texts, settings=None):
    recorder = Recorder(handler)
    client = OpenAICompatibleEmbedding(
        settings or make_settings(), transport=httpx.MockTransport(recorder)
    )
    async with client:
        result = await client.embed_async(texts)
    return result, recorder


def test_default_settings_are_disabled_and_never_call_network():
    settings = Settings(_env_file=None)
    assert settings.embedding_provider == "disabled"
    assert settings.embedding_dimensions is None
    assert settings.embedding_revision == ""
    assert settings.embedding_timeout_seconds == 15
    assert settings.embedding_api_key.get_secret_value() == ""

    def handler(request):
        raise AssertionError("network must not be used when disabled")

    client = make_client(handler, settings)
    with pytest.raises(EmbeddingError) as error:
        client.embed(["hello"])
    assert error.value.kind == "configuration"
    assert error.value.code == "provider_disabled"


def test_missing_configuration_fails_without_request():
    """Adapter is defensive even when Settings validation is bypassed."""
    calls = []

    def handler(request):
        calls.append(request)
        raise AssertionError("network must not be used when unconfigured")

    blanks = {
        "embedding_api_base": "",
        "embedding_model": "",
        "embedding_revision": "",
        SECRET_FIELD: SecretStr(""),
    }
    for missing in blanks:
        values = dict(blanks)
        values.pop(missing)
        settings = make_settings().model_copy(update=values)
        client = make_client(handler, settings)
        with pytest.raises(EmbeddingError) as error:
            client.embed(["hello"])
        assert error.value.kind == "configuration"
        assert error.value.code == "provider_unconfigured"
        assert client._client is None
    assert calls == []


def test_settings_reject_missing_provider_configuration():
    """Settings itself refuses an enabled provider with blank fields."""
    for missing in ("embedding_api_base", "embedding_model", SECRET_FIELD):
        raw = {
            "_env_file": None,
            "embedding_provider": "openai-compatible",
            "embedding_api_base": BASE,
            SECRET_FIELD: FAKE_KEY,
            "embedding_model": MODEL,
            "embedding_revision": REVISION,
            "embedding_dimensions": 3,
        }
        raw.pop(missing)
        with pytest.raises(ValidationError):
            Settings(**raw)


def test_secret_is_hidden_from_repr_and_errors():
    settings = make_settings()
    assert FAKE_KEY not in repr(settings)
    assert FAKE_KEY not in str(settings)

    def handler(request):
        return httpx.Response(500, text=f"upstream failure key={FAKE_KEY}")

    recorder = Recorder(handler)
    client = OpenAICompatibleEmbedding(
        settings, transport=httpx.MockTransport(recorder)
    )
    with pytest.raises(EmbeddingError) as error:
        client.embed(["private-input-text"])
    exposed = repr(error.value) + str(error.value) + error.value.message
    assert FAKE_KEY not in exposed
    assert "private-input-text" not in exposed
    assert "upstream failure" not in exposed
    assert error.value.kind == "http"
    assert len(recorder.requests) == 1


def test_request_shape_targets_embeddings_endpoint_without_dimensions():
    result, recorder = run(
        lambda request: json_response(ok_payload(["alpha"])), ["alpha"]
    )
    assert result == [vector_for("alpha")]
    assert len(recorder.requests) == 1
    request = recorder.requests[0]
    assert request.method == "POST"
    assert str(request.url) == BASE + "/embeddings"
    assert request.headers["authorization"] == f"Bearer {FAKE_KEY}"
    body = json.loads(request.content)
    assert body == {
        "model": MODEL,
        "input": ["alpha"],
        "encoding_format": "float",
    }


def test_base_trailing_slash_is_normalized():
    settings = make_settings(embedding_api_base=BASE + "/")
    _, recorder = run(
        lambda request: json_response(ok_payload(["alpha"])),
        ["alpha"],
        settings,
    )
    assert str(recorder.requests[0].url) == BASE + "/embeddings"


def test_out_of_order_indices_are_reordered():
    texts = ["first", "second", "third"]
    result, _ = run(
        lambda request: json_response(ok_payload(texts, reverse=True)), texts
    )
    assert result == [vector_for(t) for t in texts]


def test_multiple_batches_are_chunked_and_ordered():
    texts = [f"text-{i}" for i in range(70)]
    seen_batches = []

    def handler(request):
        batch = json.loads(request.content)["input"]
        assert len(batch) <= 32
        seen_batches.append(len(batch))
        return json_response(ok_payload(batch, reverse=True))

    result, recorder = run(handler, texts)
    assert seen_batches == [32, 32, 6]
    assert len(recorder.requests) == 3
    assert result == [vector_for(t) for t in texts]


def test_enabled_provider_rejects_missing_dimensions():
    with pytest.raises(ValidationError):
        make_settings(embedding_dimensions=None)


def test_enabled_provider_rejects_missing_or_blank_revision():
    for revision in (None, "", "   ", "\t\n"):
        with pytest.raises(ValidationError):
            make_settings(embedding_revision=revision)


def test_enabled_provider_rejects_blank_model():
    for model in ("", " ", "   ", "\t"):
        with pytest.raises(ValidationError):
            make_settings(embedding_model=model)


def test_adapter_without_dimensions_fails_before_request():
    # Bypass Settings validation to prove the adapter is defensive too.
    # _check_enabled runs first, so missing dimensions surface as the same
    # controlled configuration error, with zero requests.
    settings = make_settings().model_copy(update={"embedding_dimensions": None})
    calls = []

    def handler(request):
        calls.append(request)
        return json_response(ok_payload(["alpha"]))

    client = make_client(handler, settings)
    with pytest.raises(EmbeddingError) as error:
        client.embed(["alpha"])
    assert error.value.kind == "configuration"
    assert error.value.code == "provider_unconfigured"
    assert calls == []
    assert client._client is None


def test_text_is_not_trimmed_in_request():
    result, recorder = run(
        lambda request: json_response(ok_payload(["  padded  "])),
        ["  padded  "],
    )
    assert json.loads(recorder.requests[0].content)["input"] == ["  padded  "]
    assert result == [vector_for("  padded  ")]


def test_client_is_closed_after_each_call():
    client = make_client(lambda request: json_response(ok_payload(["alpha"])))
    with client as entered:
        assert entered is client
        assert client._client is None
        entered.embed(["alpha"])
        # The client lives only for the duration of one call.
        assert client._client is None
    assert client._client is None


def test_async_context_manager_closes_client():
    async def probe():
        client = make_client(lambda request: json_response(ok_payload(["alpha"])))
        async with client as entered:
            assert entered is client
            assert await entered.embed_async(["alpha"]) == [vector_for("alpha")]
            assert client._client is None
        assert client._client is None

    asyncio.run(probe())


def test_failed_call_closes_client():
    def handler(request):
        return httpx.Response(500)

    client = make_client(handler)
    with pytest.raises(EmbeddingError):
        client.embed(["alpha"])
    assert client._client is None


@pytest.mark.parametrize(
    "make_response,kind",
    [
        (lambda: httpx.Response(500, json={"error": "boom"}), "http"),
        (lambda: httpx.Response(429, json={"error": "slow down"}), "http"),
        (lambda: httpx.Response(400, text="bad request"), "http"),
        (
            lambda: httpx.Response(302, headers={"location": "https://evil.test/"}),
            "http",
        ),
        (lambda: httpx.Response(307, headers={"location": "/other"}), "http"),
        (lambda: raw_response(b"not-json"), "response"),
        (lambda: json_response([1, 2, 3]), "response"),
        (lambda: raw_response(b"\xff\xfe\x00bad"), "response"),
        (
            lambda: raw_response(MODEL.encode() + b" \xff\xfe"),
            "response",
        ),
    ],
)
def test_bad_status_redirect_or_json_are_rejected(make_response, kind):
    recorder = Recorder(lambda request: make_response())
    client = OpenAICompatibleEmbedding(
        make_settings(), transport=httpx.MockTransport(recorder)
    )
    with pytest.raises(EmbeddingError) as error:
        client.embed(["alpha"])
    assert error.value.kind == kind
    assert len(recorder.requests) == 1  # no automatic retry


def test_invalid_utf8_body_is_controlled():
    client = make_client(lambda request: raw_response(b"\xff\xfe{}"))
    with pytest.raises(EmbeddingError) as error:
        client.embed(["alpha"])
    assert error.value.kind == "response"
    assert error.value.code == "invalid_json"


def test_redirect_is_not_followed():
    recorder = Recorder(
        lambda request: httpx.Response(
            302, headers={"location": "https://evil.test/x"}
        )
    )
    client = OpenAICompatibleEmbedding(
        make_settings(), transport=httpx.MockTransport(recorder)
    )
    with pytest.raises(EmbeddingError) as error:
        client.embed(["alpha"])
    assert error.value.code == "unexpected_redirect"
    assert len(recorder.requests) == 1
    assert {r.url.host for r in recorder.requests} == {"embed.example.test"}


def test_oversized_body_is_rejected():
    payload = {
        "model": MODEL,
        "data": [{"index": 0, "embedding": [0.1, 0.2, 0.3]}],
        "padding": "x" * (2 * 1024 * 1024 + 10),
    }
    client = make_client(lambda request: json_response(payload))
    with pytest.raises(EmbeddingError) as error:
        client.embed(["alpha"])
    assert error.value.kind == "response"
    assert error.value.code == "body_too_large"


@pytest.mark.parametrize(
    "data,code,n_texts",
    [
        # Two items, both index 0, and two texts requested: duplicate index.
        (
            [
                {"index": 0, "embedding": [0.1, 0.2, 0.3]},
                {"index": 0, "embedding": [0.1, 0.2, 0.3]},
            ],
            "invalid_index",
            2,
        ),
        # Two texts requested but only one returned: missing index.
        ([{"index": 0, "embedding": [0.1, 0.2, 0.3]}], "index_mismatch", 2),
        ([{"index": 1, "embedding": [0.1, 0.2, 0.3]}], "invalid_index", 1),
        ([{"index": True, "embedding": [0.1, 0.2, 0.3]}], "invalid_index", 1),
        ([{"index": 0.0, "embedding": [0.1, 0.2, 0.3]}], "invalid_index", 1),
        ([{"index": "0", "embedding": [0.1, 0.2, 0.3]}], "invalid_index", 1),
        ([{"embedding": [0.1, 0.2, 0.3]}], "invalid_index", 1),
        ([{"index": 0, "embedding": [0.1, 0.2]}], "dimension_mismatch", 1),
        (
            [{"index": 0, "embedding": [0.1, 0.2, 0.3, 0.4]}],
            "dimension_mismatch",
            1,
        ),
        (
            [{"index": 0, "embedding": [float("nan"), 0.2, 0.3]}],
            "invalid_value",
            1,
        ),
        (
            [{"index": 0, "embedding": [float("inf"), 0.2, 0.3]}],
            "invalid_value",
            1,
        ),
        ([{"index": 0, "embedding": [0.0, 0.0, 0.0]}], "zero_vector", 1),
        ([{"index": 0, "embedding": [True, 0.2, 0.3]}], "invalid_value", 1),
        ([{"index": 0, "embedding": [None, 0.2, 0.3]}], "invalid_value", 1),
        ([{"index": 0, "embedding": "not-a-list"}], "invalid_value", 1),
        ([], "index_mismatch", 1),
    ],
)
def test_invalid_data_items_are_rejected(data, code, n_texts):
    payload = {"model": MODEL, "data": data}
    recorder = Recorder(lambda request: json_response(payload))
    client = OpenAICompatibleEmbedding(
        make_settings(), transport=httpx.MockTransport(recorder)
    )
    texts = [f"alpha-{i}" for i in range(n_texts)]
    with pytest.raises(EmbeddingError) as error:
        client.embed(texts)
    assert error.value.code == code
    assert len(recorder.requests) == 1
    assert json.loads(recorder.requests[0].content)["input"] == texts


def test_huge_json_integer_is_controlled():
    body = (
        '{"model": "' + MODEL + '", "data": [{"index": 0, "embedding": ['
        + "9" * 400
        + ', 0.2, 0.3]}]}'
    )
    client = make_client(lambda request: raw_response(body.encode("ascii")))
    with pytest.raises(EmbeddingError) as error:
        client.embed(["alpha"])
    assert error.value.kind == "response"
    assert error.value.code == "unsupported_float"
    assert error.value.__cause__ is None


def test_huge_negative_json_integer_is_controlled():
    body = (
        '{"model": "' + MODEL + '", "data": [{"index": 0, "embedding": [-'
        + "9" * 400
        + ', 0.2, 0.3]}]}'
    )
    client = make_client(lambda request: raw_response(body.encode("ascii")))
    with pytest.raises(EmbeddingError) as error:
        client.embed(["alpha"])
    assert error.value.code == "unsupported_float"


def test_wrong_response_model_is_rejected():
    payload = ok_payload(["alpha"], model="some-other-model")
    client = make_client(lambda request: json_response(payload))
    with pytest.raises(EmbeddingError) as error:
        client.embed(["alpha"])
    assert error.value.code == "model_mismatch"


@pytest.mark.parametrize("raw", [[1, None, -3.5], ["0.1", 2, 3], [{"v": 1}, 2, 3]])
def test_non_numeric_vectors_are_rejected(raw):
    payload = {"model": MODEL, "data": [{"index": 0, "embedding": raw}]}
    client = make_client(lambda request: json_response(payload))
    with pytest.raises(EmbeddingError) as error:
        client.embed(["alpha"])
    assert error.value.code == "invalid_value"


def test_zero_vector_in_any_batch_aborts_whole_call():
    texts = [f"text-{i}" for i in range(40)]
    calls = []

    def handler(request):
        batch = json.loads(request.content)["input"]
        calls.append(len(batch))
        if len(calls) == 2:
            payload = {
                "model": MODEL,
                "data": [
                    {"index": i, "embedding": [0.0, 0.0, 0.0]}
                    for i in range(len(batch))
                ],
            }
            return json_response(payload)
        return json_response(ok_payload(batch))

    client = make_client(handler)
    with pytest.raises(EmbeddingError) as error:
        client.embed(texts)
    assert error.value.code == "zero_vector"
    assert calls == [32, 8]


def test_failing_batch_is_not_retried():
    texts = [f"text-{i}" for i in range(40)]
    calls = []

    def handler(request):
        batch = json.loads(request.content)["input"]
        calls.append(len(batch))
        if len(calls) == 2:
            return httpx.Response(503)
        return json_response(ok_payload(batch))

    client = make_client(handler)
    with pytest.raises(EmbeddingError) as error:
        client.embed(texts)
    assert error.value.kind == "http"
    assert calls == [32, 8]


def test_read_timeout_is_controlled_and_not_retried():
    def handler(request):
        raise httpx.ReadTimeout("slow")

    recorder = Recorder(handler)
    client = OpenAICompatibleEmbedding(
        make_settings(embedding_timeout_seconds=1),
        transport=httpx.MockTransport(recorder),
    )
    with pytest.raises(EmbeddingError) as error:
        client.embed(["alpha"])
    assert error.value.kind == "timeout"
    assert len(recorder.requests) == 1


def test_connect_error_does_not_leak_url_or_key():
    def handler(request):
        raise httpx.ConnectError("connect failed")

    recorder = Recorder(handler)
    client = OpenAICompatibleEmbedding(
        make_settings(), transport=httpx.MockTransport(recorder)
    )
    with pytest.raises(EmbeddingError) as error:
        client.embed(["alpha"])
    assert error.value.kind == "transport"
    exposed = repr(error.value) + str(error.value) + error.value.message
    assert FAKE_KEY not in exposed
    assert "embed.example.test" not in exposed
    assert error.value.__cause__ is None
    assert len(recorder.requests) == 1


def test_overall_deadline_covers_all_batches():
    """Two slow batches must share one deadline, not get one timeout each."""
    texts = [f"text-{i}" for i in range(40)]  # two batches
    calls = []

    async def handler(request):
        batch = json.loads(request.content)["input"]
        calls.append(len(batch))
        await asyncio.sleep(0.6)
        return json_response(ok_payload(batch))

    async def probe():
        client = OpenAICompatibleEmbedding(
            make_settings(embedding_timeout_seconds=1),
            transport=httpx.MockTransport(Recorder(handler)),
        )
        started = time.monotonic()
        with pytest.raises(EmbeddingError) as error:
            await client.embed_async(texts)
        return error.value, time.monotonic() - started

    error, elapsed = asyncio.run(probe())
    assert error.kind == "timeout"
    assert error.code in {"call_deadline", "request_timeout"}
    # 2 * 0.6s of batches would need 1.2s: the overall budget is 1s.
    assert elapsed < 1.5
    assert len(calls) >= 1


def test_single_blocking_read_respects_overall_deadline():
    """One blocking read is cut at the remaining budget, not the full timeout."""

    async def handler(request):
        await asyncio.sleep(30)
        return json_response(ok_payload(["alpha"]))

    async def probe():
        client = OpenAICompatibleEmbedding(
            make_settings(embedding_timeout_seconds=1),
            transport=httpx.MockTransport(Recorder(handler)),
        )
        started = time.monotonic()
        with pytest.raises(EmbeddingError) as error:
            await client.embed_async(["alpha"])
        return error.value, time.monotonic() - started, client

    error, elapsed, client = asyncio.run(probe())
    assert error.kind == "timeout"
    assert elapsed < 2.0
    assert client._client is None


def test_embed_inside_running_loop_is_controlled():
    async def probe():
        client = make_client(lambda request: json_response(ok_payload(["alpha"])))
        with pytest.raises(EmbeddingError) as error:
            client.embed(["alpha"])
        return error.value

    error = asyncio.run(probe())
    assert error.kind == "configuration"
    assert error.code == "event_loop_running"


def test_embed_async_works_inside_running_loop():
    async def handler(request):
        await asyncio.sleep(0)
        return json_response(ok_payload(["alpha"]))

    result, _ = run_async(handler, ["alpha"])
    assert result == [vector_for("alpha")]


def test_client_does_not_trust_environment_proxies():
    seen = {}

    async def handler(request):
        seen["trust_env"] = client._client.trust_env
        seen["follow_redirects"] = client._client.follow_redirects
        return json_response(ok_payload(["alpha"]))

    client = make_client(handler)
    client.embed(["alpha"])
    assert seen == {"trust_env": False, "follow_redirects": False}
    client.close()


@pytest.mark.parametrize(
    "texts",
    [
        [],
        "",
        [""],
        ["ok", ""],
        ["ok", 123],
        ["x" * 200001],
        [f"text-{i}" for i in range(129)],
    ],
)
def test_invalid_input_is_rejected_without_request(texts):
    def handler(request):
        raise AssertionError("no request for invalid input")

    client = make_client(handler)
    with pytest.raises(EmbeddingError) as error:
        client.embed(texts)
    assert error.value.kind == "input"


@pytest.mark.parametrize(
    "base",
    [
        "http://embed.example.test/v1",
        "ftp://embed.example.test/v1",
        "https://someone:credential@embed.example.test/v1",
        "https://embed.example.test/v1?x=1",
        "https://embed.example.test/v1#frag",
        "embed.example.test/v1",
        "/v1",
        "",
    ],
)
def test_enabled_provider_requires_absolute_https_base(base):
    with pytest.raises(ValidationError):
        make_settings(embedding_api_base=base)


@pytest.mark.parametrize(
    "field", ["embedding_api_base", "embedding_model", SECRET_FIELD]
)
def test_enabled_provider_requires_all_fields(field):
    with pytest.raises(ValidationError):
        make_settings(**{field: ""})


def test_https_base_with_v1_path_is_allowed():
    settings = make_settings(embedding_api_base="https://embed.example.test/v1/")
    assert settings.embedding_api_base == "https://embed.example.test/v1/"


def test_disabled_provider_needs_no_credentials():
    settings = Settings(_env_file=None, embedding_provider="disabled")
    adapter = OpenAICompatibleEmbedding(settings)
    assert adapter.model == ""
    assert adapter.revision == ""
    assert adapter.dimensions is None


@pytest.mark.parametrize("dimensions", [0, 2001, -1])
def test_dimensions_bounds(dimensions):
    with pytest.raises(ValidationError):
        make_settings(embedding_dimensions=dimensions)


@pytest.mark.parametrize("timeout", [0, -1, 30.5, 31])
def test_timeout_bounds(timeout):
    with pytest.raises(ValidationError):
        make_settings(embedding_timeout_seconds=timeout)


def test_embedding_credentials_are_independent_from_llm():
    settings = make_settings(release_stage="legacy")
    assert settings.embedding_api_key.get_secret_value() == FAKE_KEY
    assert settings.llm_api_key.get_secret_value() == ""
    assert settings.llm_api_base == ""


def test_production_rules_unchanged_for_disabled_embedding():
    settings = Settings(
        _env_file=None,
        app_env="production",
        auth_mode="wechat",
        release_stage="core",
        database_url="postgresql+psycopg://fixture/fixture",
        token_signing_key="k" * 32,
        wechat_app_id="fixture-app",
        wechat_app_secret="fixture-secret",
    )
    assert settings.embedding_provider == "disabled"
