"""Timeout of the HTTP decision must not start two native decodes on one GGUF context."""
import asyncio
import sys
from threading import Event
from types import SimpleNamespace

import pytest

from tools.evaluate_facet_http import LocalDecisionModel


@pytest.mark.asyncio
async def test_cancelled_decode_and_shared_client_shutdown_are_serialized(monkeypatch):
    started, release = Event(), Event()
    events = []

    class Decoder:
        def __init__(self, **kwargs):
            pass

        def create_chat_completion(self, **kwargs):
            label = kwargs["messages"][0]["content"]
            events.append("enter-" + label)
            if label == "first":
                started.set()
                assert release.wait(5)
            events.append("exit-" + label)
            return {"choices":[{"finish_reason":"stop","message":{"content":"1"}}],"usage":{}}

        def close(self):
            events.append("closed")

    monkeypatch.setitem(sys.modules,"llama_cpp",SimpleNamespace(Llama=Decoder))
    model = LocalDecisionModel("synthetic")
    try:
        one = asyncio.create_task(model.create(system="first",messages=[],max_tokens=1))
        assert await asyncio.to_thread(started.wait,5)
        one.cancel()
        with pytest.raises(asyncio.CancelledError):
            await one
        two = asyncio.create_task(model.create(system="second",messages=[],max_tokens=1))
        await asyncio.sleep(0)
        release.set()
        await two
    finally:
        release.set()
        await model.close()
        await model.close()
    assert events == ["enter-first","exit-first","enter-second","exit-second","closed"]
