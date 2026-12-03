"""Service-desk harness acceptance through DeskAgent.execute; no model network."""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from core.model_client import ProviderOutputError
from resolvedesk.agent import DeskAgent
from resolvedesk.harness import request_bytes
from resolvedesk.retrieval import HybridKnowledge
from test_resolvedesk import USER, client_with, response, store


def tool(name, key, **fields):
    call = response(tool=name, args=fields).content[0]
    return dict(call, id=key)


@pytest.mark.asyncio
async def test_two_large_logs_located_by_employee_error_code(store, monkeypatch, record_property):
    code = "ERR-710"
    records = {"RD-123456789AAA": "自检阈值=17", "RD-123456789BBB": "处置队列=蓝组"}
    logs = {key: {"audit": "正常记录😀" * 4100 + code + value + "检查完成" * 5200}
            for key, value in records.items()}
    model = client_with()
    sizes = []
    async def script(**kwargs):
        sizes.append(request_bytes(kwargs["system"], kwargs["messages"], kwargs["tools"]))
        reply = response(tool="get_service_case")
        if len(sizes) == 1:
            reply.content = [tool("get_service_case", key, ticket_id=key) for key in records]
        else:
            outputs = kwargs["messages"][-1]["content"]
            pages = [json.loads(block["content"]) for block in outputs]
            if len(sizes) == 2:
                assert all(code not in page["content_page"] for page in pages)
                reply.content = [tool("read_tool_result", f"locate-{idx}",
                                      tool_use_id=page["tool_use_id"], version=page["version"],
                                      offset=0, find=code) for idx, page in enumerate(pages)]
            else:
                # The answer comes from the returned excerpts. No oracle offsets
                # or expected answer values are supplied to the policy.
                return response("，".join(page["content_page"].split(code)[1].split("检查完成")[0]
                                        for page in pages))
        return reply
    model.messages.create = AsyncMock(side_effect=script)
    model.context_window_tokens = 16_384
    agent = DeskAgent(store, HybridKnowledge(store), model)
    monkeypatch.setattr(agent.business, "get", lambda principal, key: logs[key] if principal == USER else {})
    run, _ = store.create_run(USER, f"对比两个工单里 {code} 的记录", "two-log-replay")
    try:
        await agent.execute(USER, run["id"])
        final = store.get_run(USER, run["id"])
        assert final["status"] == "completed"
        assert final["answer"] == "，".join(records.values())
        assert len(sizes) == 3 and max(sizes) < 16_384 - 1536 - 256
        record_property("max_request_bytes", max(sizes))
        record_property("raw_log_bytes", sum(len(row["audit"].encode()) for row in logs.values()))
        record_property("observed_model_calls", len(sizes))
    finally:
        await agent.close()


@pytest.mark.asyncio
async def test_asset_last_page_has_observed_identifier(store, record_property):
    model = client_with()
    with store.db(True) as db:
        for idx in range(75):
            db.execute("INSERT INTO desk_assets VALUES(?,?,?,?,?,?)",
                       (USER.tenant, f"LT-{1000+idx}", USER.user, "测试资产"*4, "expired", "available"))
    agent = DeskAgent(store, HybridKnowledge(store), model)
    # Each decision uses only the visible directory or returned page.
    async def script(**kwargs):
        last = kwargs["messages"][-1]["content"]
        if isinstance(last, str):
            return response(tool="business_context")
        data = json.loads(last[0]["content"])
        if "sections" in data:
            listing = data["sections"]["my_assets"]
            return response(tool="business_context", args={"section":"my_assets","offset":listing["total"]-1,
                                                          "version":listing["version"], "limit":1})
        assert data["next_offset"] is None and len(data["items"]) == 1
        return response(data["items"][0]["id"])
    model.messages.create = AsyncMock(side_effect=script)
    run, _ = store.create_run(USER, "按资产编号排序，我的最后一台是什么？", "last-asset")
    try:
        await agent.execute(USER, run["id"])
        final = store.get_run(USER, run["id"])
        assert (final["status"], final["answer"]) == ("completed", "LT-1074")
        record_property("observed_model_calls", model.messages.create.call_count)
    finally:
        await agent.close()


@pytest.mark.asyncio
async def test_interrupted_dispatch_distinguished_from_received_output(store):
    model = client_with(asyncio.CancelledError(), response("恢复后取得完整结果"))
    agent = DeskAgent(store, HybridKnowledge(store), model)
    run, _ = store.create_run(USER, "咨询处理进度", "dispatch-receipt")
    try:
        with pytest.raises(asyncio.CancelledError):
            await agent.execute(USER, run["id"])
        marker = store.load_checkpoint(USER, run["id"])["model_dispatch"]
        assert len(marker["id"]) == 32 and marker["step"] == 1
        assert model.messages.create.call_count == 1
        store.resume(USER, run["id"])
        await agent.execute(USER, run["id"])
        assert store.get_run(USER, run["id"])["status"] == "completed"
        assert "model_dispatch" not in store.load_checkpoint(USER, run["id"])
        events = store.events(USER, run["id"])
        assert [e["payload"]["id"] for e in events if e["kind"]=="model_dispatch_unconfirmed"] == [marker["id"]]
        assert model.messages.create.call_count == 2
    finally:
        await agent.close()


def test_old_unverified_text_hidden_in_sse_and_trace_without_changing_cursor(store):
    from resolvedesk.trace_queries import trace_page
    run, _ = store.create_run(USER, "核对资料", "old-preview")
    store.claim(USER, run["id"])
    store.event(USER, run["id"], "answer_delta", {"text":"未经核对的旧回复", "validated":False})
    streams = store.events(USER, run["id"])
    traces = trace_page(store, USER, run["id"])["trace"]["events"]
    for rows in (streams, traces):
        assert rows[-1]["kind"] == "model_generating" and rows[-1]["payload"] == {}
        assert "未经核对的旧回复" not in str(rows)
    assert streams[-1]["seq"] == traces[-1]["seq"]


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["filtered","missing_terminal","truncated","invalid_response"])
async def test_provider_failure_cannot_finalize_or_prepare_work(store, reason):
    model = client_with(ProviderOutputError(reason))
    agent = DeskAgent(store, HybridKnowledge(store), model)
    run, _ = store.create_run(USER, "核对是否需要开工单", "ambiguous-" + reason)
    try:
        await agent.execute(USER, run["id"])
        final = store.get_run(USER, run["id"])
        assert (final["status"], final["error"], final["draft"]) == ("failed", "model_" + reason, None)
        assert not store.list_tickets(USER) and model.messages.create.call_count == 1
    finally:
        await agent.close()
