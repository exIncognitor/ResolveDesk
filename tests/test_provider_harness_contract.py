"""Offline coverage for terminal responses, window identity, and durable usage."""

import json

import anthropic
import httpx
import pytest
from cryptography.fernet import Fernet

from core.model_client import (
    ModelClient, ProviderContextLimitError, ProviderOutputError,
    checkpoint_model_matches, model_context_window, model_identity,
)
from resolvedesk.admin_api import Profile
from resolvedesk.model_admin import ManagedModelClient, ModelRegistry
from resolvedesk.store import Principal, Store


REQUEST = {"max_tokens": 30, "messages": [{"role": "user", "content": "offline"}]}
TOOL = {"type": "function", "id": "call_1", "function": {"name": "lookup", "arguments": '{"key":7}'}}


def offline_client(monkeypatch, protocol, response):
    def handle(_):
        return response()

    transport = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    if protocol == "openai":
        return ModelClient(protocol=protocol, api_key="offline", http_client=transport)
    sdk = anthropic.AsyncAnthropic(api_key="offline", max_retries=0, http_client=transport)
    monkeypatch.setattr("core.model_client._sdk_client", lambda **_: sdk)
    return ModelClient(protocol=protocol, api_key="offline")


async def call(client, streaming):
    try:
        if not streaming:
            return await client.messages.create(**REQUEST)
        async with client.messages.stream(**REQUEST) as stream:
            async for _ in stream.text_stream:
                pass
            return await stream.get_final_message()
    finally:
        await client.close()


def openai_stream(events, *, done=True):
    data = "".join("data: " + json.dumps(event) + "\n\n" for event in events)
    if done:
        data += "data: [DONE]\n\n"
    return httpx.Response(200, text=data, headers={"content-type": "text/event-stream"})


def openai_delta(finish=None, *, delta=None):
    return {"choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish}]}


@pytest.mark.asyncio
@pytest.mark.parametrize(("finish", "tool_args", "reason"), [
    (None, '{"key":7}', "missing_terminal"),
    ("length", '{"key":7}', "truncated"),
    ("content_filter", '{"key":7}', "filtered"),
    ("stop", '{"key":7}', "invalid_response"),
    ("tool_calls", None, "invalid_response"),
    ("tool_calls", "", "invalid_response"),
    ("tool_calls", '{"key":7', "invalid_response"),
    ("tool_calls", '{"key":7,"key":8}', "invalid_response"),
    ("tool_calls", "[]", "invalid_response"),
    ("tool_calls", '{"key":NaN}', "invalid_response"),
    ("tool_calls", '{"key":1e999}', "invalid_response"),
])
async def test_openai_nonstream_rejects_ambiguous_output(monkeypatch, finish, tool_args, reason):
    tool = dict(TOOL, function=dict(TOOL["function"], arguments=tool_args))
    client = offline_client(monkeypatch, "openai", lambda: httpx.Response(200, json={"choices": [
        {"finish_reason": finish, "message": {"tool_calls": [tool]}}
    ]}))
    with pytest.raises(ProviderOutputError) as error:
        await call(client, False)
    assert error.value.reason == reason
    assert client.usage_summary()["failed_or_cancelled_calls"] == 1


@pytest.mark.parametrize(("finish", "done", "reason"), [
    (None, False, "missing_terminal"),
    (None, True, "missing_terminal"),
    ("tool_calls", False, "missing_terminal"),
    ("length", True, "truncated"),
    ("content_filter", True, "filtered"),
    ("stop", True, "invalid_response"),
])
@pytest.mark.asyncio
async def test_openai_stream_requires_both_terminal_markers(monkeypatch, finish, done, reason):
    tool = dict(TOOL, index=0)
    client = offline_client(monkeypatch, "openai", lambda: openai_stream([
        openai_delta(delta={"tool_calls": [tool]}), openai_delta(finish),
    ], done=done))
    with pytest.raises(ProviderOutputError) as error:
        await call(client, True)
    assert error.value.reason == reason


def anthropic_stream(reason, *, arguments='{"key":7}', close_block=True, stop_message=True):
    events = [
        ("message_start", {"message": {"id": "msg_1", "type": "message", "role": "assistant",
          "model": "offline", "content": [], "stop_reason": None, "stop_sequence": None,
          "usage": {"input_tokens": 3, "output_tokens": 0}}}),
        ("content_block_start", {"index": 0, "content_block":
          {"type": "tool_use", "id": "tool_1", "name": "lookup", "input": {}}}),
        ("content_block_delta", {"index": 0, "delta": {"type": "input_json_delta", "partial_json": arguments}}),
    ]
    if close_block:
        events.append(("content_block_stop", {"index": 0}))
    events.append(("message_delta", {"delta": {"stop_reason": reason, "stop_sequence": None},
                                    "usage": {"output_tokens": 4}}))
    if stop_message:
        events.append(("message_stop", {}))
    data = "".join(f"event: {kind}\ndata: {json.dumps(dict(event, type=kind))}\n\n" for kind,event in events)
    return httpx.Response(200, text=data, headers={"content-type": "text/event-stream"})


@pytest.mark.asyncio
@pytest.mark.parametrize(("reason", "options", "classification"), [
    ("tool_use", {}, None),
    ("tool_use", {"arguments": '{"key":7'}, "invalid_response"),
    ("tool_use", {"close_block": False}, "invalid_response"),
    ("tool_use", {"stop_message": False}, "missing_terminal"),
    ("end_turn", {}, "invalid_response"),
    ("max_tokens", {}, "truncated"),
    ("refusal", {}, "filtered"),
])
async def test_anthropic_stream_rejects_sdk_partial_json_and_eof(monkeypatch, reason, options, classification):
    client = offline_client(monkeypatch, "anthropic", lambda: anthropic_stream(reason, **options))
    if classification is None:
        response = await call(client, True)
        assert response.stop_reason == "tool_use" and response.content[0].input == {"key": 7}
    else:
        with pytest.raises(ProviderOutputError) as error:
            await call(client, True)
        assert error.value.reason == classification


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", ["openai", "anthropic"])
@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("explicit", [False, True])
async def test_only_explicit_provider_context_errors_are_classified(monkeypatch, protocol, streaming, explicit):
    message = "prompt is too long: 15 tokens > 10 maximum" if explicit else "reduce response max_tokens"
    body = {"type": "error", "error": {"type": "invalid_request_error", "message": message}}
    client = offline_client(monkeypatch, protocol, lambda: httpx.Response(400, json=body))
    expected = ProviderContextLimitError if explicit else (
        httpx.HTTPStatusError if protocol == "openai" else anthropic.BadRequestError
    )
    with pytest.raises(expected):
        await call(client, streaming)


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", ["openai", "anthropic"])
async def test_provider_classifies_context_error_inside_successful_stream(monkeypatch, protocol):
    body = {"type": "error", "error": {"type": "invalid_request_error", "code": "context_length_exceeded"}}

    def response():
        if protocol == "openai":
            return openai_stream([body])
        return httpx.Response(200, text="event: error\ndata: " + json.dumps(body) + "\n\n",
                              headers={"content-type": "text/event-stream"})

    client = offline_client(monkeypatch, protocol, response)
    with pytest.raises(ProviderContextLimitError):
        await call(client, True)


@pytest.mark.asyncio
async def test_context_like_payload_on_rate_limit_is_not_a_retry_signal(monkeypatch):
    body = {"error": {"code": "context_length_exceeded"}}
    client = offline_client(monkeypatch, "openai", lambda: httpx.Response(429, json=body))
    with pytest.raises(httpx.HTTPStatusError):
        await call(client, True)


def profile(**updates):
    return {"name": "offline", "protocol": "openai", "model": "model-x", "base_url": "https://models.example/v1",
            "api_key": "offline-key", "currency": "USD",
            "prices": {"input": "1", "output": "2", "cached_input": "0.1", "cache_write_input": "3"},
            **updates}


@pytest.mark.asyncio
async def test_profile_revision_pins_identity_and_window(monkeypatch, tmp_path):
    monkeypatch.setenv("RESOLVEDESK_MODEL_CONTEXT_WINDOW_TOKENS", "50000")
    store = Store(tmp_path / "profiles.sqlite3")
    support = Principal("one", "support", "support")
    try:
        registry = ModelRegistry(store, Fernet.generate_key())
        managed = ManagedModelClient(registry)
        async with managed.scope(support, "default") as client:
            legacy = {key: model_identity(client)[key] for key in ("model", "base_url", "protocol")}
            assert checkpoint_model_matches(legacy, managed)
            assert model_context_window(managed) == 50000

        saved = registry.save(support, profile(context_window_tokens=5000))
        registry.activate(support, saved["id"], saved["revision"])
        async with managed.scope(support, "original"):
            original = model_identity(managed)
            assert original["profile_id"] == saved["id"] and original["profile_revision"] == 1
            legacy = {key: original[key] for key in ("model", "base_url", "protocol")}
            assert not checkpoint_model_matches(legacy, managed)
            assert not checkpoint_model_matches(None, managed)
            assert model_context_window(managed) == 5000
            old_ui_payload = profile(prices={"input": "1", "output": "2", "cached_input": "0.1"})
            values = Profile(**old_ui_payload).values()
            registry.save(support, values, saved["id"], 1)
            assert checkpoint_model_matches(original, managed)

        async with managed.scope(support, "after revision"):
            assert model_context_window(managed) == 5000
            assert not checkpoint_model_matches(original, managed)
            assert registry.describe(support)["prices"]["cache_write_input"] == "3"

        value = registry.save(support, profile(context_window_tokens=None), saved["id"], 2)
        assert value["revision"] == 3
        async with managed.scope(support, "custom window unavailable"):
            assert model_context_window(managed) is None

        registry.save(support, profile(context_window_tokens=5000), saved["id"], 3)
        registry.save(support, profile(model="model-y", prices={}), saved["id"], 4)
        assert registry.describe(support)["context_window_tokens"] is None
        assert registry.describe(support)["prices"]["cache_write_input"] is None
    finally:
        store.close()


@pytest.mark.asyncio
async def test_usage_migrates_legacy_rows_and_accounts_for_cache_read_write(tmp_path):
    store = Store(tmp_path / "legacy.sqlite3")
    support = Principal("one", "support", "support")
    try:
        with store.db(True) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS model_profiles(id TEXT PRIMARY KEY,tenant TEXT,name TEXT,protocol TEXT,
                    model TEXT,base_url TEXT,key_cipher TEXT,currency TEXT,prices TEXT,revision INTEGER,created REAL,updated REAL);
                CREATE TABLE IF NOT EXISTS model_usage(id TEXT PRIMARY KEY,tenant TEXT,owner TEXT,context TEXT,
                    profile_id TEXT,profile_revision INTEGER,model TEXT,currency TEXT,status TEXT,input_tokens INTEGER,
                    output_tokens INTEGER,cached_tokens INTEGER,estimated_cost TEXT,prices TEXT,created REAL,finished REAL);
            """)
            now = db.now()
            db.execute("INSERT INTO model_usage VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       ("legacy", "one", "support", "old", "p", 1, "old", "USD", "completed",
                        100, 20, 0, "0.001", "{}", now, now))
        key = Fernet.generate_key()
        registry = ModelRegistry(store, key)
        ModelRegistry(store, key)  # Repeat startup against the same database.
        saved = registry.save(support, profile())
        registry.activate(support, saved["id"], 1)

        async def invoke(context, finish, usage):
            client = registry.for_actor(support, context)
            document = {"choices": [{"finish_reason": finish, "message": {"content": "text"}}], "usage": usage}
            client._http_client = httpx.AsyncClient(transport=httpx.MockTransport(
                lambda _: httpx.Response(200, json=document)))
            return await call(client, False)

        hit = {"prompt_tokens": 100, "completion_tokens": 20,
               "prompt_tokens_details": {"cached_tokens": 20, "cache_write_tokens": 10}}
        await invoke("read_write", "stop", hit)
        await invoke("usage_missing", "stop", None)
        await invoke("breakdown_missing", "stop", {"prompt_tokens": 100, "completion_tokens": 20})
        await invoke("inconsistent_breakdown", "stop", {"prompt_tokens": 100, "completion_tokens": 20,
                     "prompt_tokens_details": {"cached_tokens": 20, "cache_write_tokens": 90}})
        with pytest.raises(ProviderOutputError, match="truncated"):
            await invoke("charged_truncation", "length", hit)
        report = registry.usage(support)
        rows = {row["context"]: row for row in report["recent"]}
        assert rows["old"]["estimated_cost"] == "0.001" and rows["old"]["token_accounting_version"] is None
        assert rows["read_write"]["cached_tokens"] == 20 and rows["read_write"]["cache_write_tokens"] == 10
        assert rows["read_write"]["estimated_cost"] == "0.000142" and rows["read_write"]["total_input_tokens"] == 100
        assert rows["breakdown_missing"]["cached_tokens"] is None
        assert rows["inconsistent_breakdown"]["estimated_cost"] is None
        assert rows["charged_truncation"]["status"] == "failed" and rows["charged_truncation"]["estimated_cost"] == "0.000142"
        assert rows["usage_missing"]["input_tokens"] is None and rows["usage_missing"]["estimated_cost"] is None
        assert report["estimated_costs"] == {"USD": "0.001284"}
        assert report["cache_read_unavailable_calls"] == 4 and report["cache_write_unavailable_calls"] == 4
        assert report["usage_unavailable_calls"] == 1 and report["legacy_usage_calls"] == 1
    finally:
        store.close()


@pytest.mark.asyncio
async def test_openai_wire_usage_distinguishes_explicit_zero_and_unreported_writes(monkeypatch):
    def response():
        return httpx.Response(200, json={
            "choices": [{"finish_reason": "stop", "message": {"content": "text"}}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 2,
                      "prompt_cache_hit_tokens": 0, "prompt_cache_miss_tokens": 20},
        })

    client = offline_client(monkeypatch, "openai", response)
    result = await call(client, False)
    assert result.usage.cache_read_input_tokens == 0
    assert result.usage.cache_creation_input_tokens is None
    assert client.usage_summary()["cache_read_unavailable_calls"] == 0
    assert client.usage_summary()["cache_write_unavailable_calls"] == 1


@pytest.mark.asyncio
async def test_anthropic_use_totals_include_cache_and_estimates_need_only_used_prices(monkeypatch, tmp_path):
    store = Store(tmp_path / "anthropic.sqlite3")
    support = Principal("one", "support", "support")
    try:
        registry = ModelRegistry(store, Fernet.generate_key())
        value = registry.save(support, profile(protocol="anthropic", prices={"input": "1", "output": "2",
                                                                           "cache_write_input": "3"}))
        registry.activate(support, value["id"], 1)
        client = registry.for_actor(support, "anthropic")
        document = {"id": "msg_1", "type": "message", "role": "assistant", "model": "offline",
                    "content": [{"type": "text", "text": "test"}], "stop_reason": "end_turn",
                    "usage": {"input_tokens": 100, "output_tokens": 20,
                              "cache_read_input_tokens": 0, "cache_creation_input_tokens": 10}}
        synthetic = offline_client(monkeypatch, "anthropic", lambda: httpx.Response(200, json=document))
        client._client = synthetic._sdk()
        await call(client, False)
        row = registry.usage(support)["recent"][0]
        assert row["total_input_tokens"] == 110 and row["cached_tokens"] == 0
        assert row["estimated_cost"] == "0.00017"
    finally:
        store.close()
