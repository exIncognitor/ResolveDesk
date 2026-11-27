from copy import deepcopy
import asyncio

import pytest

from resolvedesk.agent import TOOLS
from resolvedesk.environment_memory import personal_os
from resolvedesk.harness import DATA_BOUNDARY, ContextTooLarge, bounded_request, read_signature
from resolvedesk.memory import ScopedMemory
from resolvedesk.store import encode
from test_memory_maintenance import conversation, drain, store
from test_resolvedesk import DeskAgent, FakeEmbedding, HybridKnowledge, USER, client_with, response
from tools.evaluate_agent_harness import evaluate


def test_compaction_preserves_latest_turn_protocol_and_checkpoint(monkeypatch):
    monkeypatch.setenv("RESOLVEDESK_CONTEXT_WINDOW","16384")
    context = {"current_draft":{"access_level":"read"}, "memory":{"relevant_history":["旧"*16000]},
               "evidence":[{"citation":"C-example","content":"有效依据"}]}
    system = "instructions" + DATA_BOUNDARY + encode(context)
    messages = [{"role":"user","content":"旧问题"},{"role":"assistant","content":"旧回复"}]*18 + [
        {"role":"user","content":"改为只读"},
        {"role":"assistant","content":[{"type":"tool_use","name":"knowledge_search","input":{},"id":"k"}]},
        {"role":"user","content":[{"type":"tool_result","tool_use_id":"k","content":"有效依据"}]}]
    original = deepcopy(messages)
    prompt, sent, metrics = bounded_request(system,messages,TOOLS,context)
    assert messages == original and "旧"*16000 in system
    assert sent == original[-3:] and "有效依据" in prompt and '"access_level":"read"' in prompt
    assert metrics["sent_bytes"] + metrics["output_reserve"] + metrics["framing_reserve"] <= metrics["window"]


def test_required_input_larger_than_window(monkeypatch):
    monkeypatch.setenv("RESOLVEDESK_CONTEXT_WINDOW","8192")
    with pytest.raises(ContextTooLarge):
        bounded_request("系统约束",[{"role":"user","content":"重要约束"*10000}],TOOLS,{})


def test_stall_signature_ignores_latency_but_respects_evidence_errors_and_arguments():
    call = {"name":"knowledge_search","input":{"query":"VPN"}}
    hit = {"items":[{"citation":"a","content":"证据"}],"latency_ms":4}
    def sign(data, action=call, error=False):
        return read_signature([action],[{"content":encode(data),"is_error":error}])
    assert sign(hit) == sign(dict(hit,latency_ms=300,cached=True))
    assert sign(hit) != sign(dict(hit,items=[]))
    assert sign(hit) != sign(hit,dict(call,input={"query":"DNS"}))
    assert sign(hit,error=True) is None and sign(dict(hit,degraded=True)) is None
    assert sign(hit,dict(call,name="external_tool")) is None


@pytest.mark.parametrize("phrase",["同事用的是 macOS","我临时使用 Ubuntu","我不是用 Windows 10",
                                   "如果我用 Windows 11，可以吗？","我用的是 Ubuntu 服务器"])
def test_model_cannot_persist_an_os_from_a_short_ambiguous_quote(phrase):
    value = next(term for term in ("macOS","Windows 10","Windows 11","Ubuntu") if term in phrase)
    rows = [{"role":"user","seq":1,"content":phrase}]
    candidate = {"category":"environment","field":"os","value":value,"quote":value,"source_seq":1}
    assert personal_os(phrase,1) is None
    assert ScopedMemory._validated_facts([candidate],rows) == []


@pytest.mark.asyncio
async def test_immediate_correction_beats_a_recalled_old_operating_system(store):
    memory = ScopedMemory(store,FakeEmbedding(),None)
    old = conversation(store,message="我的电脑是 Windows 11。VPN 断线。")
    await memory.remember(USER,old)
    await drain(memory)
    run, _ = store.create_run(USER,"我现在用的是 Ubuntu 24。VPN 还是断线。","new-os-with-old-recall")
    assert memory.inspect(USER)["profile"]["os"] == "Windows 11"
    context = await memory.context(USER,run["id"])
    assert any("Windows 11" in row["content"] for row in context["relevant_history"])
    assert context["profile"]["os"] == context["current_environment"]["os"] == "Ubuntu 24"
    assert context["current_environment"]["source_seq"] > 0


@pytest.mark.asyncio
async def test_paired_scenarios_at_the_runtime_entry(monkeypatch):
    monkeypatch.setenv("RESOLVEDESK_CONTEXT_WINDOW","16384")
    result = await evaluate()
    assert result["passed"] == result["total"], result["cases"]


@pytest.mark.asyncio
async def test_resume_after_stall_checkpoint_makes_no_extra_call(store,monkeypatch):
    model = client_with(response(tool="business_context"),response(tool="business_context"))
    agent = DeskAgent(store,HybridKnowledge(store),model)
    run, _ = store.create_run(USER,"请列出资源","stall-and-resume")
    save = store.checkpoint
    def interrupt(p,run_id,state):
        save(p,run_id,state)
        if state.get("stalled"):
            raise asyncio.CancelledError()
    monkeypatch.setattr(store,"checkpoint",interrupt)
    try:
        with pytest.raises(asyncio.CancelledError):
            await agent.execute(USER,run["id"])
        assert store.get_run(USER,run["id"])["status"] == "paused"
        store.resume(USER,run["id"])
        await agent.execute(USER,run["id"])
        assert store.get_run(USER,run["id"])["status"] == "awaiting_input"
        assert model.messages.create.call_count == 2
    finally:
        await agent.close()
