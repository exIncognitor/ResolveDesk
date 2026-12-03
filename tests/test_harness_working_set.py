"""Offline verification of scoped result paging and provider budget recovery."""
import asyncio
from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agents.agent_orchestrator import Request
from agents.tools import AgentToolSpec
from core.model_client import ProviderContextLimitError
from resolvedesk.agent import DeskAgent
from resolvedesk.business import BusinessService
from resolvedesk.harness import ContextTooLarge, DATA_BOUNDARY, invoke_bounded, repeated_reads
from resolvedesk.roles import ITTechnicalAgent, build_it_tools
from resolvedesk.store import encode
from resolvedesk.working_set import PAGE_BYTES, byte_length, result_page, result_version
from test_resolvedesk import OTHER, USER, HybridKnowledge, client_with, response, store


def action(name, key, args=None):
    reply = response(tool=name, args=args)
    reply.content[0]["id"] = key
    return reply


def page_args(page, offset):
    return {"tool_use_id": page["tool_use_id"], "version": page["version"], "offset": offset}


def test_unicode_pages_cover_the_middle_and_round_trip():
    call = {"id": "read", "name": "get_service_case"}
    payload = encode({"audit": '处理步骤\"😀' * 1500 + "中段唯一信息" + "完成" * 3000})
    seek = payload.index("中段唯一信息")
    assert result_page(call, payload, offset=seek)["content_page"].startswith("中段唯一信息")
    parts = []
    offset = 0
    while offset is not None:
        page = result_page(call, payload, offset=offset)
        assert page["version"] == result_version(payload)
        assert byte_length(encode(encode(page))) <= PAGE_BYTES
        parts.append(page["content_page"])
        offset = page["next_offset"]
    assert "".join(parts) == payload
    with pytest.raises(ValueError):
        result_page(call, payload, offset=len(payload)+1)


def test_business_catalog_pages_are_ordered_scoped_and_versioned(store):
    service = BusinessService(store)
    rows = [(USER.tenant, f"LT-{i:04d}", USER.user, "模拟设备" * 6, "expired", "available") for i in range(70)]
    with store.db(True) as db:
        for row in list(reversed(rows)) + [(OTHER.tenant,"LT-9999",OTHER.user,"别人的设备","expired","available")]:
            db.execute("INSERT INTO desk_assets VALUES(?,?,?,?,?,?)", row)
    directory = service.read_catalog(USER)
    assert directory["sections"]["my_assets"]["total"] == 70
    first = service.read_catalog(USER, section="my_assets", limit=3)
    second = service.read_catalog(USER, section="my_assets", offset=first["next_offset"], version=first["version"], limit=2)
    assert [item["id"] for item in second["items"]] == ["LT-0003","LT-0004"]
    assert service.read_catalog(OTHER)["my_assets"][0]["id"] == "LT-9999"
    with store.db(True) as db:
        db.execute("UPDATE desk_assets SET status='repairing' WHERE tenant=? AND owner=? AND id='LT-0003'", (USER.tenant,USER.user))
    with pytest.raises(ValueError, match="版本"):
        service.read_catalog(USER, section="my_assets", offset=3, version=first["version"])


@pytest.mark.asyncio
async def test_main_reads_middle_of_large_current_tool_payload(store, monkeypatch):
    raw = {"audit":"状态😀"*2400 + "处理中段唯一记录" + "完成"*2500}
    sought = encode(raw).index("处理中段唯一记录")
    seen = []
    async def create(**kwargs):
        seen.append(kwargs)
        if len(seen) == 1:
            return action("get_service_case", "business-audit", {"ticket_id":"RD-123456789ABC"})
        last = kwargs["messages"][-1]["content"][0]
        page = json.loads(last["content"])
        if len(seen) == 2:
            assert page["tool_use_id"] == last["tool_use_id"] == "business-audit"
            assert "处理中段唯一记录" not in page["content_page"]
            return action("read_tool_result","read-middle",page_args(page,sought))
        assert last["tool_use_id"] == "read-middle" and page["offset"] == sought
        assert "处理中段唯一记录" in page["content_page"]
        return response("已定位处理中段唯一记录。")
    client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock(side_effect=create)), close=AsyncMock(),
                             context_window_tokens=16000)
    agent = DeskAgent(store,HybridKnowledge(store),client)
    monkeypatch.setattr(agent.business,"get",lambda p,ticket_id: raw if p==USER else {})
    run,_ = store.create_run(USER,"帮我核对指定工单的中段记录","harness-middle")
    try:
        await agent.execute(USER,run["id"])
        assert store.get_run(USER,run["id"])["status"] == "completed", store.events(USER,run["id"])
        checkpoints = store.load_checkpoint(USER,run["id"])
        assert encode(raw) == checkpoints["messages"][2]["content"][0]["content"]
        assert len(seen) == 3
        assert {event["payload"]["window"] for event in store.events(USER,run["id"])
                if event["kind"] == "context_budget"} == {16000}
    finally:
        await agent.close()


@pytest.mark.asyncio
async def test_knowledge_reread_rechecks_current_scope(store, monkeypatch):
    cid = "C-" + "a"*24
    original = {"citation":cid,"version":"known-version","content":"当前授权原文"*700}
    text = encode(original)
    calls = [{"role":"user","content":"请查原文"},
             {"role":"assistant","content":action("read_knowledge_citation","reference",{"citation":cid}).content},
             {"role":"user","content":[{"type":"tool_result","tool_use_id":"reference","content":text}]}]
    kb = HybridKnowledge(store)
    monkeypatch.setattr(kb,"validate_citations",lambda p,citations: {cid:original} if p==USER else {})
    agent = DeskAgent(store,kb,client_with())
    args = {"tool_use_id":"reference","version":result_version(text),"offset":1000}
    try:
        assert (await agent._read_tool_page(USER,args,calls,{cid:original},"general",{},set()))["offset"] == 1000
        with pytest.raises(RuntimeError,match="authorization"):
            await agent._read_tool_page(OTHER,args,calls,{cid:original},"general",{},set())
        monkeypatch.setattr(kb,"validate_citations",lambda p,citations: {cid:original|{"version":"new-version"}})
        with pytest.raises(RuntimeError,match="version"):
            await agent._read_tool_page(USER,args,calls,{cid:original},"general",{},set())
    finally:
        await agent.close()


@pytest.mark.asyncio
async def test_resume_does_not_publish_pending_answer_based_on_old_business_observation(store, monkeypatch):
    client = client_with(action("get_service_case","live-case",{"ticket_id":"RD-123456789ABC"}),
                         response("旧工单信息"), response("已重新处理，请核对当前工单状态"))
    agent = DeskAgent(store,HybridKnowledge(store),client)
    monkeypatch.setattr(agent.business,"get",lambda p,ticket_id:{"state":"旧工单信息"})
    run,_ = store.create_run(USER,"核对指定工单","harness-live-resume")
    save = store.checkpoint
    interrupted = False
    def interrupt(p,run_id,state):
        nonlocal interrupted
        save(p,run_id,state)
        if state["step"] == 1 and state.get("pending") and not interrupted:
            interrupted = True
            raise asyncio.CancelledError()
    monkeypatch.setattr(store,"checkpoint",interrupt)
    try:
        with pytest.raises(asyncio.CancelledError):
            await agent.execute(USER,run["id"])
        store.resume(USER,run["id"])
        await agent.execute(USER,run["id"])
        assert client.messages.create.call_count == 3
        assert client.messages.create.call_args.kwargs["messages"][-1]["content"] == "核对指定工单"
        assert "旧工单信息" not in encode(client.messages.create.call_args.kwargs["messages"])
        assert store.get_run(USER,run["id"])["answer"] == "已重新处理，请核对当前工单状态"
        assert any(event["kind"]=="working_set_refresh" for event in store.events(USER,run["id"]))
    finally:
        await agent.close()


@pytest.mark.asyncio
async def test_specialist_uses_scoped_page_and_stops_repeated_stable_mcp_reads(store):
    payload = {"source":"external_mcp","content":"终端处理"*1100 + "中间校验值" + "记录"*1200}
    sought = encode(payload).index("中间校验值")
    name = "mcp_support_lookup"
    spec = AgentToolSpec(name,"Read terminal information",{"type":"object"},lambda req,args:payload,("technical",),True)
    kb = HybridKnowledge(store)
    services = SimpleNamespace(store=store,knowledge=kb,external_tools=lambda role:{name:spec} if role=="technical" else {})
    run,_ = store.create_run(USER,"读取中间记录","specialist-pages")
    seen = []
    async def create(**kwargs):
        seen.append(kwargs)
        if len(seen) == 1:
            return action(name,"specialist-read")
        last = kwargs["messages"][-1]["content"][0]
        page = json.loads(last["content"])
        if len(seen) == 2:
            assert last["tool_use_id"] == page["tool_use_id"] == "specialist-read"
            return action("read_tool_result","specialist-page",page_args(page,sought))
        assert "中间校验值" in page["content_page"]
        return response("已定位中间校验值。")
    client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock(side_effect=create)))
    specialist = ITTechnicalAgent(client,"offline-test")
    specialist.set_shared_tools(build_it_tools(services)|{name:spec})
    request = Request("读取中间记录",USER.user,run["id"],principal=USER,executing_role="technical")
    result = await specialist._call_llm(request)
    assert result.status == "success" and result.tools_used == [name,"read_tool_result"]

    client.messages.create = AsyncMock(side_effect=[action(name,"first"),action(name,"second")])
    result = await specialist._call_llm(request)
    assert result.status == "partial" and client.messages.create.call_count == 2


def test_stall_signature_respects_mcp_changes_and_degradation():
    name = "mcp_desk_read"
    calls = [{"name":name,"input":{"code":"X10"}}]
    state = {}
    def observe(**metadata):
        data = {"structured":{"value":"middle"},"cached":False}|metadata
        return repeated_reads(state,calls,[{"content":encode(data)}],{name})
    assert not observe()
    assert observe(cached=True)
    assert not observe(structured={"value":"changed"})
    assert not observe(structured={"value":"changed"},truncated=True)
    assert not observe(structured={"value":"changed"})


@pytest.mark.asyncio
async def test_only_explicit_context_overflow_can_retry_a_smaller_request():
    context = {"memory":{"relevant_history":["旧记忆"*1200]},"current_draft":{"priority":"high"}}
    system = "必要指令" + DATA_BOUNDARY + encode(context)
    messages = [{"role":"user","content":"最新更正"}]
    original = deepcopy(messages)
    sent = []
    async def send(prompt, turns):
        sent.append((prompt,turns))
        if len(sent)==1:
            raise ProviderContextLimitError("explicit provider error")
        return "accepted"
    assert await invoke_bounded(SimpleNamespace(context_window_tokens=20000),system,messages,[],context,send,
                                output_reserve=500) == "accepted"
    assert "旧记忆" in sent[0][0] and "旧记忆" not in sent[1][0]
    assert "high" in sent[1][0] and sent[1][1] == original == messages
    for error, can_retry in ((TimeoutError(),True),(ProviderContextLimitError(),False)):
        rejected = AsyncMock(side_effect=error)
        with pytest.raises(type(error)):
            await invoke_bounded(SimpleNamespace(),system,messages,[],context,rejected,
                                 output_reserve=500,retry_allowed=lambda:can_retry)
        assert rejected.call_count == 1
    rejected = AsyncMock(side_effect=ProviderContextLimitError())
    with pytest.raises(ProviderContextLimitError):
        await invoke_bounded(SimpleNamespace(),system,messages,[],context,rejected,output_reserve=500)
    assert rejected.call_count == 2
    required = AsyncMock()
    with pytest.raises(ContextTooLarge):
        await invoke_bounded(SimpleNamespace(context_window_tokens=100),system,messages,[],context,required,output_reserve=500)
    assert required.call_count == 0
