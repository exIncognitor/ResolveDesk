"""Provider input observations calibrate only unchanged, turn-local model prefixes."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import agents.agent_orchestrator as orchestration
from core.model_client import ProviderContextLimitError
from resolvedesk.agent import DeskAgent
from resolvedesk.harness import APPENDED_MESSAGE_RESERVE, ContextTooLarge, DATA_BOUNDARY, invoke_bounded
from resolvedesk.store import encode
from test_resolvedesk import HybridKnowledge, USER, client_with, response, store


def usage(total, *, cache_read=0, cache_write=0):
    return SimpleNamespace(usage=SimpleNamespace(input_tokens=total, output_tokens=8,
                                                cache_read_input_tokens=cache_read,
                                                cache_creation_input_tokens=cache_write))


def user(text):
    return {"role":"user", "content":text}


def assistant(text):
    return {"role":"assistant", "content":text}


async def observe(client, state, messages, *, context=None, tools=(), model="seed-model",
                  scope=("turn",1), system="fixed system", send=None, output_reserve=500):
    budgets = []
    await invoke_bounded(
        client, system, messages, list(tools), context or {}, send or AsyncMock(return_value=usage(800)),
        output_reserve=output_reserve, anchor_state=state, anchor_scope=scope, model=model,
        on_budget=lambda budget, retry: budgets.append((budget,retry)),
    )
    return budgets


@pytest.mark.asyncio
async def test_openai_total_plus_increment_has_independent_token_and_byte_limits(monkeypatch):
    monkeypatch.delenv("RESOLVEDESK_CONTEXT_WINDOW", raising=False)
    client = SimpleNamespace(protocol="openai",context_window_tokens=4600)
    state = {}
    messages = [user("abcdefgh"*350)]
    initial = await observe(client,state,messages,send=AsyncMock(return_value=usage(800,cache_read=700)))
    appended = [assistant("追加"*215)]
    later = await observe(client,state,messages+appended)
    first, updated = initial[0][0], later[0][0]
    assert first["estimate"] == "utf8_bytes"
    assert updated["estimate"] == "provider_total_plus_utf8_delta"
    assert updated["anchor_input_tokens"] == 800
    assert updated["appended_utf8_bytes"] == updated["sent_bytes"] - first["sent_bytes"]
    assert updated["estimated_input_tokens"] == 800+updated["appended_utf8_bytes"]+APPENDED_MESSAGE_RESERVE
    assert updated["estimated_input_tokens"] <= updated["input_limit_tokens"] < updated["sent_bytes"]
    assert updated["sent_bytes"] <= updated["request_limit_bytes"]
    assert "abcdefgh" not in encode(state)


@pytest.mark.asyncio
@pytest.mark.parametrize("change",["system","tool_order","prefix","prefix_order","scope","requested_model","profile_model"])
async def test_changed_request_cannot_reuse_actual_tokens(change):
    client = SimpleNamespace(protocol="openai", model="profile-model")
    tools = [{"name":"read_a"},{"name":"read_b"}]
    state = {}
    original = [user("现有问题")]
    await observe(client,state,original,tools=tools)
    system, model, scope = "fixed system", "seed-model", ("turn",1)
    if change == "system": system = "changed system"
    if change == "tool_order": tools.reverse()
    if change == "prefix": original = [user("已更正问题")]
    if change == "prefix_order": original = [{"content":"现有问题","role":"user"}]
    if change == "scope": scope = ("turn",2)
    if change == "requested_model": model = "different-model"
    if change == "profile_model": client.model = "different-profile"
    budget = (await observe(client,state,original+[assistant("后续")],tools=tools,
                            system=system,model=model,scope=scope))[0][0]
    assert budget["estimate"] == "utf8_bytes" and budget["anchor_input_tokens"] is None


@pytest.mark.asyncio
async def test_explicit_provider_retry_drops_anchor_and_recomputes_compacted_prefix(monkeypatch):
    monkeypatch.delenv("RESOLVEDESK_CONTEXT_WINDOW", raising=False)
    client = SimpleNamespace(protocol="openai",context_window_tokens=10000)
    state = {}
    context = {"memory":{"relevant_history":["原有记忆"*350]},"current_draft":{"priority":"high"}}
    system = "fixed" + DATA_BOUNDARY + encode(context)
    original = [user("现在核对")]
    await observe(client,state,original,context=context,system=system)
    send = AsyncMock(side_effect=[ProviderContextLimitError(),usage(300)])
    budgets = await observe(client,state,original+[assistant("已收到")],context=context,system=system,send=send)
    first, retry = budgets
    assert first[1] is False and first[0]["anchor_input_tokens"] == 800
    assert retry[1] is True and retry[0]["anchor_input_tokens"] is None
    assert retry[0]["sent_bytes"] <= first[0]["sent_bytes"]*4//5
    assert "relevant_history" in retry[0]["edits"] and state["total_input_tokens"] == 300


@pytest.mark.asyncio
async def test_normal_projection_cannot_reuse_tokens_for_trimmed_system(monkeypatch):
    monkeypatch.delenv("RESOLVEDESK_CONTEXT_WINDOW", raising=False)
    client = SimpleNamespace(protocol="openai",context_window_tokens=3000)
    state = {}
    context = {"memory":{"relevant_history":["原有记忆"*90]}}
    system = "fixed" + DATA_BOUNDARY + encode(context)
    original = [user("现在核对")]
    await observe(client,state,original,context=context,system=system)
    reply = assistant("需要保留"*140)
    budget = (await observe(client,state,original+[reply],context=context,system=system))[0][0]
    assert "relevant_history" in budget["edits"]
    assert budget["estimate"] == "utf8_bytes"


@pytest.mark.asyncio
async def test_anthropic_total_requires_all_components_and_byte_cap_still_applies(monkeypatch):
    monkeypatch.setenv("RESOLVEDESK_CONTEXT_WINDOW","1000")
    client = SimpleNamespace(protocol="anthropic",context_window_tokens=1200)
    state = {}
    messages = [user("简短")]
    await observe(client,state,messages,send=AsyncMock(return_value=usage(10,cache_read=40,cache_write=5)))
    assert state["total_input_tokens"] == 55
    await observe(client,state,messages,send=AsyncMock(return_value=usage(10,cache_read=None,cache_write=0)))
    assert state == {}

    await observe(client,state,messages,send=AsyncMock(return_value=usage(10)))
    send = AsyncMock()
    with pytest.raises(ContextTooLarge):
        await observe(client,state,messages+[assistant("长"*80)],send=send)
    assert send.call_count == 0


@pytest.mark.asyncio
async def test_main_checkpoint_and_next_request_use_observed_prefix(store, monkeypatch):
    model_call = response(tool="get_service_case",args={"ticket_id":"RD-123456789ABC"})
    model_call.usage = usage(600).usage
    client = client_with(model_call,response("已查到相关工单"))
    client.protocol = "openai"
    agent = DeskAgent(store,HybridKnowledge(store),client)
    monkeypatch.setattr(agent.business,"get",lambda p,ticket:{"status":"pending_approval"})
    run,_ = store.create_run(USER,"核对工单","anchor-main-runtime")
    try:
        await agent.execute(USER,run["id"])
        metrics = [event["payload"] for event in store.events(USER,run["id"]) if event["kind"]=="context_budget"]
        assert store.get_run(USER,run["id"])["status"] == "completed"
        assert [item["anchor_input_tokens"] for item in metrics] == [None,600]
        store.reply(USER,run["id"],"核对工单",request_key="anchor-main-next-turn")
        client.messages.create.side_effect = [response("已核对新一轮问题")]
        await agent.execute(USER,run["id"])
        metrics = [event["payload"] for event in store.events(USER,run["id"]) if event["kind"]=="context_budget"]
        assert [item["anchor_input_tokens"] for item in metrics] == [None,600,None]
    finally:
        await agent.close()


@pytest.mark.asyncio
async def test_specialist_keeps_anchor_only_inside_consultation(monkeypatch):
    observed = []
    async def budgeted(*args, **kwargs):
        kwargs["on_budget"] = lambda metrics, retry: observed.append(metrics["anchor_input_tokens"])
        return await invoke_bounded(*args,**kwargs)
    monkeypatch.setattr(orchestration,"invoke_bounded",budgeted)
    first = response(tool="lookup_error_code",args={"error_code":"401"})
    first.usage = usage(450).usage
    client = client_with(first,response("已查看错误码"),response("这是下一次咨询"))
    client.protocol = "openai"
    specialist = orchestration.TechnicalAgent(client,"internal")
    req = orchestration.Request("核对错误码",USER.user,"known-run")
    await specialist._call_llm(req)
    await specialist._call_llm(req)
    assert observed == [None,450,None]
