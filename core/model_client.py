"""Configured model transport and token telemetry; no spending limits or ledger."""
from __future__ import annotations

from contextlib import asynccontextmanager
import json
import os
import re
from types import SimpleNamespace
from urllib.parse import urlsplit
import uuid


class ProviderContextLimitError(ValueError):
    """The provider explicitly rejected the request for exceeding its context window."""


class ProviderOutputError(ValueError):
    """The provider did not deliver an executable final response."""

    def __init__(self, reason):
        self.reason = reason
        super().__init__({
            "truncated": "Model output truncated",
            "filtered": "Model output filtered",
            "missing_terminal": "Model response ended without a terminal event",
            "invalid_response": "Invalid final model response",
        }[reason])


class _ProviderResponseError(RuntimeError):
    """A structured provider error that cannot be classified more specifically."""


_CONTEXT_CODES = {
    "context_length_exceeded", "context_window_exceeded", "context_limit_exceeded",
    "max_context_length_exceeded", "model_context_window_exceeded", "prompt_too_long",
}
_CONTEXT_MESSAGE = re.compile(
    r"\b(?:this |the )?model(?:'s)? maximum context length is [\d,]+\b"
    r"|^prompt is too long(?::\s*[\d,]+ tokens?\s*>\s*[\d,]+(?: maximum)?\b|[.!]?$)"
    r"|\binput length and max_tokens exceed (?:the )?(?:model(?:'s)? )?context (?:limit|window)\b",
    re.IGNORECASE,
)
MAX_CONTEXT_WINDOW_TOKENS = 2**31 - 1  # Portable SQL INTEGER storage.
_UNSET = object()


def _sdk_client(**kwargs):
    from anthropic import AsyncAnthropic
    return AsyncAnthropic(**kwargs)


def model_identity(client):
    if callable(getattr(type(client), 'model_identity', None)):
        return client.model_identity()
    if isinstance(client, ModelClient):
        identity = {key: getattr(client, key) for key in ('protocol', 'model', 'base_url')}
        if client.profile_revision is not None:
            identity["profile_id"], identity["profile_revision"] = client.profile_revision
        return identity
    value = getattr(client, 'model', None)
    return {'protocol': 'injected', 'model': value if isinstance(value, str) else type(client).__name__}


def checkpoint_model_matches(saved, client):
    current = model_identity(client)
    if saved == current:
        return True
    if current.get("profile_id") not in {None, "environment"} or current.get("profile_revision") not in {None, 0}:
        return False
    # Legacy checkpoints never pinned a tenant profile. An environment binding
    # can recover the old transport identity if the transport settings still match.
    legacy = {key: value for key, value in current.items() if key not in {"profile_id", "profile_revision"}}
    return saved is None or saved == legacy


def validated_context_window(value):
    if value is not None and (type(value) is not int or not 1 <= value <= MAX_CONTEXT_WINDOW_TOKENS):
        raise ValueError("Model context window must be a positive integer token count")
    return value


def model_context_window(client):
    value = getattr(client, "context_window_tokens", None)
    return validated_context_window(value) if type(value) is int else None


def _value(value):
    if hasattr(value, "model_dump"):
        return value.model_dump(exclude_none=True)
    if isinstance(value, dict):
        return {key: _value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_value(item) for item in value]
    return value


def _text(content):
    if isinstance(content, str):
        return content
    if content is None:
        return ""
    blocks = _value(content)
    if any(block.get("type") != "text" for block in blocks):
        raise ValueError("This model adapter accepts text and function tools only")
    return "\n".join(block.get("text", "") for block in blocks)


def _chat_payload(kwargs, model, stream=False):
    """Translate the application's Messages contract into Chat Completions."""
    data = dict(kwargs)
    messages = []
    if data.get("system"):
        messages.append({"role": "system", "content": _text(data["system"])})
    for message in data.get("messages", []):
        role, content = message["role"], _value(message.get("content", ""))
        if isinstance(content, str):
            messages.append({"role": role, "content": content})
            continue
        text, calls, results = [], [], []
        for block in content:
            kind = block.get("type")
            if kind == "text":
                text.append(block.get("text", ""))
            elif kind == "tool_use" and role == "assistant":
                calls.append({"id": block["id"], "type": "function",
                              "function": {"name": block["name"], "arguments": json.dumps(block.get("input", {}), ensure_ascii=False)}})
            elif kind == "tool_result" and role == "user":
                results.append({"role": "tool", "tool_call_id": block["tool_use_id"],
                                "content": ("Tool error: " if block.get("is_error") else "") + _text(block.get("content", ""))})
            else:
                raise ValueError("Unsupported message content for Chat Completions")
        messages.extend(results)
        if text or calls:
            item = {"role": role, "content": "\n".join(text) or None}
            if calls:
                item["tool_calls"] = calls
            messages.append(item)
    payload = {"model": model, "messages": messages}
    for name in ("max_tokens", "temperature", "top_p"):
        if name in data:
            payload[name] = data[name]
    if data.get("stop_sequences"):
        payload["stop"] = data["stop_sequences"]
    if data.get("tools"):
        payload["tools"] = [{"type": "function", "function": {"name": tool["name"],
                            "description": tool.get("description", ""), "parameters": tool["input_schema"]}}
                            for tool in data["tools"]]
        choice = data.get("tool_choice", {"type": "auto"})
        kind = choice.get("type") if isinstance(choice, dict) else choice
        payload["tool_choice"] = {"any": "required", "auto": "auto", "none": "none"}.get(kind, kind)
        if kind == "tool":
            payload["tool_choice"] = {"type": "function", "function": {"name": choice["name"]}}
    if stream:
        payload.update(stream=True, stream_options={"include_usage": True})
    return payload


def _usage(raw):
    if not isinstance(raw, dict):
        return None
    input_tokens, output_tokens = raw.get("prompt_tokens"), raw.get("completion_tokens")
    if any(type(n) is not int or n < 0 for n in (input_tokens, output_tokens)):
        return None
    details = raw.get("prompt_tokens_details")
    valid = details is None or isinstance(details, dict)
    details = details if isinstance(details, dict) else {}
    read = _token_count(details.get("cached_tokens"))
    hit = _token_count(raw.get("prompt_cache_hit_tokens"))
    miss = _token_count(raw.get("prompt_cache_miss_tokens"))
    write = _token_count(details.get("cache_write_tokens"))
    valid &= all(raw_value is None or parsed is not None for raw_value, parsed in (
        (details.get("cached_tokens"), read), (details.get("cache_write_tokens"), write),
        (raw.get("prompt_cache_hit_tokens"), hit), (raw.get("prompt_cache_miss_tokens"), miss),
    ))
    if (read is not None and hit is not None and read != hit
            or hit is not None and miss is not None and hit + miss != input_tokens):
        valid = False
    read = read if read is not None else hit
    if (read or 0) + (write or 0) > input_tokens:
        valid = False
    return SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens,
                           cache_read_input_tokens=read if valid else None,
                           cache_creation_input_tokens=write if valid else None,
                           cache_breakdown_valid=valid)


def _token_count(value):
    return value if type(value) is int and value >= 0 else None


def token_usage(usage, protocol):
    """Keep omitted cache counters unknown and preserve the provider's input counter."""
    inputs, outputs, read, write = (
        _token_count(getattr(usage, key, None))
        for key in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    )
    if protocol == "openai":
        if inputs is not None:
            if read is not None and read > inputs:
                read = None
            if write is not None and write > inputs:
                write = None
            if read is not None and write is not None and read + write > inputs:
                read = write = None
        total = inputs
    else:
        total = inputs + read + write if all(n is not None for n in (inputs, read, write)) else None
    return inputs, outputs, read, write, total


def _reported_error(body):
    error = body.get("error", body) if isinstance(body, dict) else None
    if isinstance(error, dict):
        for field in ("code", "type"):
            code = error.get(field)
            if isinstance(code, str) and code.lower() in _CONTEXT_CODES:
                return ProviderContextLimitError("Provider rejected the request for exceeding its context window")
        message = error.get("message")
        if isinstance(message, str) and _CONTEXT_MESSAGE.search(message):
            return ProviderContextLimitError("Provider rejected the request for exceeding its context window")
    return _ProviderResponseError("Model provider reported a response error")


async def _check_status(response):
    if response.status_code in {400, 413, 422}:
        await response.aread()
        try:
            error = _reported_error(response.json())
        except ValueError:
            pass
        else:
            if isinstance(error, ProviderContextLimitError):
                raise error
    response.raise_for_status()


def _anthropic_context_failure(error):
    from anthropic import APIStatusError

    if isinstance(error, APIStatusError) and error.status_code in {200, 400, 413, 422}:
        classified = _reported_error(error.body)
        if isinstance(classified, ProviderContextLimitError):
            return classified
    return None


def _tool_json(arguments):
    def reject_constant(_):
        raise ValueError("Non-finite JSON number")

    def object_from_pairs(pairs):
        value = dict(pairs)
        if len(value) != len(pairs):
            raise ValueError("Duplicate JSON property")
        return value

    try:
        value = json.loads(arguments, parse_constant=reject_constant, object_pairs_hook=object_from_pairs)
    except (TypeError, ValueError, RecursionError):
        raise ProviderOutputError("invalid_response") from None
    if not isinstance(value, dict):
        raise ProviderOutputError("invalid_response")
    return value


def _stop_reason(reason, *, truncated, filtered, accepted):
    if reason is None or reason == "":
        raise ProviderOutputError("missing_terminal")
    if reason in truncated:
        raise ProviderOutputError("truncated")
    if reason in filtered:
        raise ProviderOutputError("filtered")
    if reason not in accepted:
        raise ProviderOutputError("invalid_response")


def _validate_tool_blocks(blocks, stop_reason):
    seen = set()
    for block in blocks:
        if not isinstance(block, dict):
            raise ProviderOutputError("invalid_response")
        kind = block.get("type")
        if kind == "tool_use":
            identity, name = block.get("id"), block.get("name")
            arguments = block.get("input")
            if (not isinstance(identity, str) or not identity.strip() or identity in seen
                    or not isinstance(name, str) or not name.strip() or not isinstance(arguments, dict)):
                raise ProviderOutputError("invalid_response")
            try:
                # A JSON numeric overflow may already have been decoded into
                # Python infinity even if the original syntax was valid.
                json.dumps(arguments, allow_nan=False)
            except (TypeError, ValueError, RecursionError):
                raise ProviderOutputError("invalid_response") from None
            seen.add(identity)
        elif kind == "text":
            if not isinstance(block.get("text"), str):
                raise ProviderOutputError("invalid_response")
        elif kind not in ("thinking", "redacted_thinking"):
            raise ProviderOutputError("invalid_response")
    if bool(seen) != (stop_reason == "tool_use"):
        raise ProviderOutputError("invalid_response")


def _chat_message(model, message, finish, usage, identity=""):
    _stop_reason(finish, truncated=("length",), filtered=("content_filter",),
                 accepted=("stop", "tool_calls"))
    if not isinstance(message, dict):
        raise ProviderOutputError("invalid_response")
    if message.get("refusal"):
        raise ProviderOutputError("filtered")
    content = message.get("content")
    calls = message.get("tool_calls")
    legacy = message.get("function_call")
    if ((content is not None and not isinstance(content, str))
            or (calls is not None and not isinstance(calls, list))):
        raise ProviderOutputError("invalid_response")
    # Legacy function_call lacks the tool ID needed for a valid follow-up.
    if legacy is not None:
        raise ProviderOutputError("invalid_response")
    blocks = [{"type": "text", "text": content}] if content else []
    for call in calls or []:
        if not isinstance(call, dict) or call.get("type") != "function" or not isinstance(call.get("function"), dict):
            raise ProviderOutputError("invalid_response")
        function = call["function"]
        blocks.append({"type": "tool_use", "id": call.get("id"), "name": function.get("name"),
                       "input": _tool_json(function.get("arguments"))})
    reason = "tool_use" if finish == "tool_calls" else "end_turn"
    _validate_tool_blocks(blocks, reason)
    return SimpleNamespace(id=identity, model=model, content=blocks, stop_reason=reason, usage=usage)


def _anthropic_message(response):
    reason = getattr(response, "stop_reason", None)
    _stop_reason(reason, truncated=("max_tokens", "model_context_window_exceeded"),
                 filtered=("refusal", "content_filter"), accepted=("end_turn", "stop_sequence", "tool_use"))
    content = _value(getattr(response, "content", None))
    if not isinstance(content, list):
        raise ProviderOutputError("invalid_response")
    _validate_tool_blocks(content, reason)
    return response


class _ProviderStream:
    def __init__(self):
        self.usage = None
        self._failure = None
        self._iterator = self._track_failure()

    @property
    def text_stream(self):
        return self._iterator

    async def _track_failure(self):
        try:
            async for text in self._consume():
                yield text
        except (ProviderOutputError, ProviderContextLimitError) as error:
            self._failure = error
            raise
        except (TypeError, ValueError, AttributeError, KeyError, IndexError):
            # SDK stream deserializers also raise on broken frame data or JSON.
            self._failure = ProviderOutputError("invalid_response")
            raise self._failure from None
        except Exception as error:
            self._failure = error
            raise

    async def get_final_message(self):
        async for _ in self._iterator:
            pass
        if self._failure is not None:
            raise self._failure
        return self._final_message()


class _ChatStream(_ProviderStream):
    def __init__(self, response, model):
        self.response, self.model = response, model
        self.text, self.calls, self.finish, self.identity = [], {}, None, ""
        self.terminal = self.refused = False
        super().__init__()

    def _event(self, raw):
        if raw.strip() == "[DONE]":
            self.terminal = True
            return []
        try:
            event = json.loads(raw)
        except ValueError:
            raise ProviderOutputError("invalid_response") from None
        if not isinstance(event, dict):
            raise ProviderOutputError("invalid_response")
        if event.get("error") is not None:
            raise _reported_error(event)
        self.identity = self.identity or event.get("id", "")
        if event.get("usage") is not None and self.finish is not None:
            self.usage = _usage(event["usage"])
        emitted = []
        choices = event.get("choices", [])
        if not isinstance(choices, list):
            raise ProviderOutputError("invalid_response")
        for choice in choices:
            if not isinstance(choice, dict) or choice.get("index", 0) != 0 or self.finish is not None:
                raise ProviderOutputError("invalid_response")
            self.finish = choice.get("finish_reason")
            if self.finish is not None and event.get("usage") is not None:
                self.usage = _usage(event["usage"])
            if self.finish in ("length", "content_filter"):
                continue
            delta = choice.get("delta")
            delta = {} if delta is None else delta
            if not isinstance(delta, dict) or delta.get("function_call") is not None:
                raise ProviderOutputError("invalid_response")
            self.refused |= bool(delta.get("refusal"))
            if self.refused:
                continue
            value = delta.get("content")
            if value is not None and not isinstance(value, str):
                raise ProviderOutputError("invalid_response")
            if value:
                self.text.append(value)
                emitted.append(value)
            parts = delta.get("tool_calls")
            parts = [] if parts is None else parts
            if not isinstance(parts, list):
                raise ProviderOutputError("invalid_response")
            for part in parts:
                self._tool_part(part)
        return emitted

    def _tool_part(self, part):
        if not isinstance(part, dict) or type(part.get("index")) is not int or part["index"] < 0:
            raise ProviderOutputError("invalid_response")
        if part.get("type", "function") != "function":
            raise ProviderOutputError("invalid_response")
        target = self.calls.setdefault(part["index"], {"type": "function", "id": "",
                                       "function": {"name": "", "arguments": ""}})
        if part.get("id") is not None:
            if not isinstance(part["id"], str) or (target["id"] and target["id"] != part["id"]):
                raise ProviderOutputError("invalid_response")
            target["id"] = part["id"]
        function = part.get("function")
        function = {} if function is None else function
        if not isinstance(function, dict):
            raise ProviderOutputError("invalid_response")
        for field in ("name", "arguments"):
            value = function.get(field)
            if value is not None:
                if not isinstance(value, str):
                    raise ProviderOutputError("invalid_response")
                target["function"][field] += value

    async def _consume(self):
        data = []
        async for line in self.response.aiter_lines():
            if line.startswith("data:"):
                data.append(line[5:].lstrip())
            elif not line and data:
                for value in self._event("\n".join(data)):
                    yield value
                data.clear()
                if self.terminal:
                    break

    def _final_message(self):
        if self.refused or self.finish == "content_filter":
            raise ProviderOutputError("filtered")
        if self.finish == "length":
            raise ProviderOutputError("truncated")
        if not self.terminal:
            raise ProviderOutputError("missing_terminal")
        indices = sorted(self.calls)
        if indices != list(range(len(self.calls))):
            raise ProviderOutputError("invalid_response")
        message = {"content": "".join(self.text), "tool_calls": [self.calls[i] for i in indices]}
        return _chat_message(self.model, message, self.finish, self.usage, self.identity)


class _AnthropicStream(_ProviderStream):
    def __init__(self, stream):
        self.stream = stream
        self.response = None
        self.started = False
        self.stop_reason = None
        self.blocks = {}
        self.closed_blocks = set()
        super().__init__()

    async def _consume(self):
        async for event in self.stream:
            if event.type == "message_start":
                if self.started:
                    raise ProviderOutputError("invalid_response")
                self.started = True
            elif event.type == "content_block_start":
                if event.index in self.blocks:
                    raise ProviderOutputError("invalid_response")
                self.blocks[event.index] = [event.content_block, []]
            elif event.type == "content_block_delta":
                if event.index not in self.blocks or event.index in self.closed_blocks:
                    raise ProviderOutputError("invalid_response")
                if event.delta.type == "text_delta":
                    if self.blocks[event.index][0].type != "text":
                        raise ProviderOutputError("invalid_response")
                    yield event.delta.text
                elif event.delta.type == "input_json_delta":
                    block, fragments = self.blocks[event.index]
                    if block.type != "tool_use" or getattr(block, "input", None) != {}:
                        raise ProviderOutputError("invalid_response")
                    fragments.append(event.delta.partial_json)
            elif event.type == "content_block_stop":
                if event.index not in self.blocks or event.index in self.closed_blocks:
                    raise ProviderOutputError("invalid_response")
                self.closed_blocks.add(event.index)
            elif event.type == "message_delta":
                reason = event.delta.stop_reason
                if reason is not None:
                    if self.stop_reason is not None:
                        raise ProviderOutputError("invalid_response")
                    self.stop_reason = reason
            elif event.type == "message_stop":
                self.response = event.message
                self.usage = getattr(event.message, "usage", None)
                break

    def _final_message(self):
        if self.response is None:
            if self.stop_reason in ("max_tokens", "model_context_window_exceeded"):
                raise ProviderOutputError("truncated")
            if self.stop_reason in ("refusal", "content_filter"):
                raise ProviderOutputError("filtered")
            raise ProviderOutputError("missing_terminal")
        if not self.started or self.stop_reason is None:
            raise ProviderOutputError("missing_terminal")
        response = _anthropic_message(self.response)
        if response.stop_reason != self.stop_reason:
            raise ProviderOutputError("invalid_response")
        if set(self.blocks) != self.closed_blocks or set(self.blocks) != set(range(len(response.content))):
            raise ProviderOutputError("invalid_response")
        for index, (block, fragments) in self.blocks.items():
            if block.type == "tool_use" and fragments:
                if _tool_json("".join(fragments)) != getattr(response.content[index], "input", None):
                    raise ProviderOutputError("invalid_response")
        return response


class _Messages:
    def __init__(self, owner):
        self.owner = owner

    async def create(self, **kwargs):
        owner = self.owner
        call_id = owner._begin()
        usage = None
        try:
            if owner.protocol == "anthropic":
                response = await owner._sdk().messages.create(**(dict(kwargs) | {"model": owner.model}))
                usage = getattr(response, "usage", None)
                _anthropic_message(response)
            else:
                result = await owner._http().post(owner.chat_url, json=_chat_payload(kwargs, owner.model),
                                                  headers=owner._headers())
                await _check_status(result)
                try:
                    data = result.json()
                except ValueError:
                    raise ProviderOutputError("invalid_response") from None
                if not isinstance(data, dict):
                    raise ProviderOutputError("invalid_response")
                if data.get("error") is not None:
                    raise _reported_error(data)
                usage = _usage(data.get("usage"))
                choices = data.get("choices")
                if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
                    raise ProviderOutputError("invalid_response")
                choice = choices[0]
                if choice.get("index", 0) != 0:
                    raise ProviderOutputError("invalid_response")
                response = _chat_message(owner.model, choice.get("message"),
                                         choice.get("finish_reason"), usage, data.get("id", ""))
        except BaseException as error:
            owner._record(call_id, usage, failed=True)
            if owner.protocol == "anthropic":
                classified = _anthropic_context_failure(error)
                if classified:
                    raise classified from None
            raise
        owner._record(call_id, usage)
        return response

    @asynccontextmanager
    async def stream(self, **kwargs):
        owner = self.owner
        call_id = owner._begin()
        stream = None
        try:
            if owner.protocol == "anthropic":
                async with owner._sdk().messages.stream(**(dict(kwargs) | {"model": owner.model})) as transport:
                    stream = _AnthropicStream(transport)
                    yield stream
                    await stream.get_final_message()
            else:
                async with owner._http().stream("POST", owner.chat_url, json=_chat_payload(kwargs, owner.model, True),
                                                 headers=owner._headers()) as result:
                    await _check_status(result)
                    stream = _ChatStream(result, owner.model)
                    yield stream
                    await stream.get_final_message()
        except BaseException as error:
            owner._record(call_id, getattr(stream, "usage", None), failed=True)
            if owner.protocol == "anthropic":
                classified = _anthropic_context_failure(error)
                if classified:
                    raise classified from None
            raise
        owner._record(call_id, stream.usage)


class ModelClient:
    """One configured provider per client; API keys are never returned by describe()."""
    def __init__(self, *, api_key=None, base_url=None, model=None, protocol=None,
                 context_window_tokens=_UNSET, profile_revision=None, usage_observer=None, **kwargs):
        self._usage_observer = usage_observer
        self.protocol = (protocol or os.getenv("RESOLVEDESK_MODEL_PROTOCOL") or "anthropic").strip().lower()
        if self.protocol not in {"anthropic", "openai"}:
            raise ValueError("RESOLVEDESK_MODEL_PROTOCOL must be anthropic or openai")
        self.model = (model or os.getenv("RESOLVEDESK_MODEL") or os.getenv("ANTHROPIC_MODEL") or "deepseek-flash").strip()
        self._key = api_key or os.getenv("RESOLVEDESK_MODEL_API_KEY") or os.getenv("ANTHROPIC_API_KEY") or ""
        default_url = "https://api.deepseek.com/anthropic" if self.protocol == "anthropic" else "https://api.deepseek.com/v1"
        old_url = os.getenv("ANTHROPIC_BASE_URL") if self.protocol == "anthropic" else None
        self.base_url = str(base_url or os.getenv("RESOLVEDESK_MODEL_BASE_URL") or old_url or default_url).rstrip("/")
        parsed = urlsplit(self.base_url)
        if (not self.model or parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.username or parsed.password or parsed.query or parsed.fragment):
            raise ValueError("Invalid server-side model configuration")
        if context_window_tokens is _UNSET:
            raw_window = os.getenv("RESOLVEDESK_MODEL_CONTEXT_WINDOW_TOKENS", "").strip()
            try:
                context_window_tokens = int(raw_window) if raw_window else None
            except ValueError:
                raise ValueError("Invalid RESOLVEDESK_MODEL_CONTEXT_WINDOW_TOKENS") from None
        self.context_window_tokens = validated_context_window(context_window_tokens)
        self.profile_revision = profile_revision
        self.chat_url = self.base_url if self.base_url.endswith("/chat/completions") else self.base_url + "/chat/completions"
        self._client = None
        self._http_client = kwargs.get("http_client") if self.protocol == "openai" else None
        self._timeout = kwargs.get("timeout", 25)
        self._options = dict(kwargs, api_key=self._key, base_url=self.base_url, max_retries=0)
        self._calls = self._failed = 0
        self._usage_totals = dict.fromkeys(
            ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_write_input_tokens", "total_input_tokens"), 0
        )
        self._missing = dict.fromkeys(("usage_unavailable_calls", "cache_read_unavailable_calls", "cache_write_unavailable_calls"), 0)
        self.worker = uuid.uuid4().hex[:12]
        self.messages = _Messages(self)

    def _sdk(self):
        if self._client is None:
            self._client = _sdk_client(**self._options)
        return self._client

    def _http(self):
        if self._http_client is None:
            import httpx
            self._http_client = httpx.AsyncClient(timeout=self._timeout)
        return self._http_client

    def _headers(self):
        return {"Authorization": "Bearer " + self._key, "Content-Type": "application/json"}

    def _begin(self):
        return self._usage_observer.begin() if self._usage_observer else None

    def _record(self, call_id, usage, *, failed=False):
        if self._usage_observer and call_id:
            try:
                self._usage_observer.finish(call_id, usage=usage, failed=failed)
            except Exception:
                # The durable started row remains unknown. Never replay a paid response.
                import logging
                logging.getLogger(__name__).error('Model usage settlement unavailable; record retained as unknown')

        if failed:
            self._failed += 1
        else:
            self._calls += 1
        counts = token_usage(usage, self.protocol)
        for key, count in zip(self._usage_totals, counts):
            if count is not None:
                self._usage_totals[key] += count
        inputs, outputs, read, write, _ = counts
        self._missing["usage_unavailable_calls"] += inputs is None or outputs is None
        self._missing["cache_read_unavailable_calls"] += read is None
        self._missing["cache_write_unavailable_calls"] += write is None

    def describe(self):
        return {"protocol": self.protocol, "model": self.model, "base_url": self.base_url,
                "context_window_tokens": self.context_window_tokens, "configured": bool(self._key)}

    def usage_summary(self):
        return {"scope": "current_client_worker", "worker": self.worker, "completed_calls": self._calls,
                "failed_or_cancelled_calls": self._failed, **self._missing, **self._usage_totals}

    async def close(self):
        if self._client is not None:
            await self._client.close()
        if self._http_client is not None:
            await self._http_client.aclose()


@asynccontextmanager
async def model_scope(client, principal, context):
    if callable(getattr(type(client), 'scope', None)):
        async with client.scope(principal, context) as bound: yield bound
    else:
        yield client

