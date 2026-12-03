"""Replay owned service cases with the same input-reading policy in both budget modes."""
import asyncio
from copy import deepcopy
import json
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import resolvedesk.agent as runtime
from resolvedesk.harness import bounded_request, request_bytes
from resolvedesk.retrieval import HybridKnowledge
from resolvedesk.store import encode
from resolvedesk.working_set import PAGE_SPEC, require_result, tool_results
from test_it_workflows import ACCESS, REPAIR, SUPPORT, USER, action, store, submit
from test_resolvedesk import response


def call(name, tool_id, **args):
    result = response(tool=name, args=args)
    result.content[0]["id"] = tool_id
    return result


@pytest.mark.asyncio
@pytest.mark.parametrize("window", [12000,65536])
@pytest.mark.parametrize("policy", ["pages_only", "turn_summary"])
@pytest.mark.parametrize("interrupt", [False, True], ids=["continuous","resume_after_grant"])
async def test_service_continuation(store, monkeypatch, record_property, policy, interrupt, window):
    monkeypatch.delenv("RESOLVEDESK_CONTEXT_WINDOW", raising=False)
    original = runtime.invoke_bounded
    if policy == "pages_only":
        async def pages_only(*args, **kwargs):
            kwargs.pop("turn_state", None)
            return await original(*args, **kwargs)
        monkeypatch.setattr(runtime, "invoke_bounded", pages_only)

    access = submit(store, ACCESS, key="compaction-access")["id"]
    repair = submit(store, REPAIR, key="compaction-repair")["id"]
    with store.db(True) as db:
        db.execute("UPDATE service_audit SET note=? WHERE ticket_id=?", ("往期处理记录😀"*1500, access))
    question = f"更正，维修的是 LT-1001。核对 {access} 的当前状态，再核对 {repair} 的设备。"
    sizes, rereads = [], []
    stopped = False
    async def choose(**request):
        nonlocal stopped
        sizes.append(request_bytes(request["system"],request["messages"],request["tools"]))
        assert any(m["content"] == question for m in request["messages"])
        reads = {c["id"]: json.loads(out["content"]) for c,out in tool_results(request["messages"])}
        if "access" not in reads:
            return call("get_service_case", "access", ticket_id=access)
        if "repair" not in reads:
            return call("get_service_case", "repair", ticket_id=repair)
        if interrupt and not stopped:
            stopped = True
            raise asyncio.CancelledError()
        facts = {}
        for message in request["messages"]:
            if message["role"]=="assistant" and isinstance(message["content"],list):
                for block in message["content"]:
                    if block.get("type")=="text" and block["text"].startswith("已核对 "):
                        facts.update(json.loads(block["text"][4:]))
        missing = []
        for key, field, path in (("access","status","status"), ("repair","asset_id","fields.asset_id")):
            row = reads[key]
            val = row.get("observed_fields",{}).get(path)
            val = val or (row.get("fields",{}).get(field) if key=="repair" else row.get(field))
            excerpt = reads.get(key+"_detail",row).get("content_page","")
            match = re.search(r'"'+field+r'":"([^"]+)"',excerpt)
            if val or match:
                facts[key] = val or match[1]
            if key not in facts:
                rereads.append(key)
                missing.append(call("read_tool_result",key+"_detail",tool_use_id=key,version=row["version"],
                                    offset=0,find='"'+field+'":').content[0])
        if missing:
            plan=response(tool="read_tool_result")
            plan.content = [{"type":"text","text":"已核对 "+encode(facts)}, *missing]
            return plan
        return response(f"{facts['access']} / {facts['repair']}")

    client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock(side_effect=choose)), close=AsyncMock(),
                             context_window_tokens=window)
    agent = runtime.DeskAgent(store,HybridKnowledge(store),client)
    run,_ = store.create_run(USER,question,"owned-service-cases")
    expected = "pending_approval"
    try:
        if interrupt:
            with pytest.raises(asyncio.CancelledError):
                await agent.execute(USER,run["id"])
            checkpoint = store.load_checkpoint(USER,run["id"])
            if policy == "turn_summary" and window == 12000:
                assert checkpoint["turn_compaction"]["first_kept_tool_ids"] == ["repair"]
            else:
                assert not checkpoint.get("turn_compaction")
            assert "往期处理记录" in encode(checkpoint["messages"])
            expected = action(agent.business,SUPPORT,agent.business.get(USER,access),"approve")["status"]
            store.resume(USER,run["id"])
        await agent.execute(USER,run["id"])
        final = store.get_run(USER,run["id"])
        assert (final["status"], final["answer"]) == ("completed", expected+" / LT-1001"), (final.get("error"),rereads,sizes)
        if interrupt:
            assert any(e["kind"]=="working_set_refresh" for e in store.events(USER,run["id"]))
        expect_reread = policy == "pages_only" or window == 65536
        assert len(rereads) == expect_reread
        assert len(sizes) == 3 + expect_reread + 3 * interrupt
        for field,value in dict(model_calls=len(sizes),extra_detail_reads=len(rereads),input_bytes=sum(sizes),
                                peak_bytes=max(sizes),expected_status=expected,observed=final["answer"]).items():
            record_property(field,value)
    finally:
        await agent.close()


def transcript(name="get_service_case", **props):
    value = encode({"audit":"占位"*1800,"status":"approved","version":4, **props})
    notes=[{"role":"user","content":"我把申请期限更正为七天。"}]
    for key in ("check","verify"):
        notes.extend([{"role":"assistant","content":call(name,key).content},
                      {"role":"user","content":[{"type":"tool_result","tool_use_id":key,"content":value}]}])
    return notes


def test_reconstructed_cut_is_bound_to_raw_source_and_retains_protocol_pairs(monkeypatch):
    monkeypatch.delenv("RESOLVEDESK_CONTEXT_WINDOW",raising=False)
    messages = transcript()
    original = deepcopy(messages)
    state = {}
    tools = [PAGE_SPEC, {"name":"get_service_case"}]
    def render(window):
        return bounded_request("instructions", messages, tools, {}, window=window, output_reserve=300,turn_state=state)
    _,first,metrics = render(7100)
    assert metrics["compacted_read_batches"] == 1 and state["through"]==3
    assert first[0] == messages[0] and len(tool_results(first)) == 2
    observed=json.loads(first[2]["content"][0]["content"])
    assert observed["observed_fields"]["status"]=="approved"
    locator=observed["read_tool_result"]
    assert require_result(messages,locator,{"get_service_case"})[1]==messages[2]["content"][0]["content"]
    assert messages == original
    persisted=json.loads(json.dumps(state))
    assert render(65536)[1] == first and state == persisted
    messages[2]["content"][0]["content"] = encode({"status":"revoked"})
    _,changed,metrics = render(65536)
    assert not state and not metrics["compacted_read_batches"]
    assert json.loads(changed[2]["content"][0]["content"]) == {"status":"revoked"}


@pytest.mark.parametrize("barrier",["error","write","truncated","missing_pair","bad_retained_pair","new_employee_turn"])
def test_summary_never_skips_a_barrier(monkeypatch,barrier):
    from resolvedesk.turn_compaction import prefix_views
    messages=transcript()
    if barrier=="error":
        messages[2]["content"][0]["is_error"]=True
    elif barrier=="write":
        messages[1]["content"][0]["name"]="prepare_ticket"
    elif barrier=="truncated":
        messages=transcript(truncated=True)
    elif barrier=="missing_pair":
        messages[2]["content"][0]["tool_use_id"]="another"
    elif barrier=="bad_retained_pair":
        messages[4]["content"][0]["tool_use_id"]="another"
    else:
        messages.insert(3,{"role":"user","content":"改为新的工单"})
    assert list(prefix_views(messages,{"read_tool_result","get_service_case"})) == []


def test_compaction_preserves_visible_license_expiry_in_mixed_batch():
    from resolvedesk.turn_compaction import prefix_views
    messages = transcript()
    messages[1]["content"].append(call("get_service_case", "license").content[0])
    original = encode({"license":{"expires":1758001234.0}, "status":"active", "audit":"a"*400})
    messages[2]["content"].append({"type":"tool_result","tool_use_id":"license","content":original})
    _, view = next(prefix_views(messages, {"get_service_case","read_tool_result"}))
    assert view[2]["content"][1]["content"] == original
    assert "observed_fields" in json.loads(view[2]["content"][0]["content"])


def test_summary_identifiers_must_come_from_covered_evidence():
    from resolvedesk.memory import grounded_narrative
    older=[{"role":"user","seq":2,"content":"遇到 AUTH-812，LT-1001 已重启。"}]
    text="复现 AUTH-812。查另一台 LT-2222。工单 RD-ABCDEF123456 已批准。"
    assert grounded_narrative(text,older,"") == "复现 AUTH-812。"
    assert grounded_narrative("复核 ERR-102。",older,"user#1: 遇到 ERR-102") == "复核 ERR-102。"
    assert grounded_narrative("复核 ERR-102。",older,"模型推测 ERR-102") == ""
    assert grounded_narrative("长"*1801,older,"") == ""


def test_operational_summary_keeps_negation_and_actor():
    from resolvedesk.memory import grounded_narrative
    source = [{"role":"user","seq":4,"content":"工单 RD-ABCDEF123456 还在等待批准。设备 LT-1001 没有重启。"}]
    invented = "工单 RD-ABCDEF123456 已批准。设备 LT-1001 已重启。第一张工单已批准。"
    assert grounded_narrative(invented, source, "") == ""
    assert grounded_narrative(source[0]["content"], source, "") == source[0]["content"]
    question = [{"role":"user","seq":5,"content":"设备 LT-1001 已重启？"}]
    assert grounded_narrative("设备 LT-1001 已重启。", question, "") == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("withdraw", [False,True], ids=["same_version","withdrawn"])
async def test_paused_read_summary_reuses_only_authorized_knowledge(store,monkeypatch,withdraw):
    monkeypatch.delenv("RESOLVEDESK_CONTEXT_WINDOW",raising=False)
    certificate, gateway = ["C-"+s*24 for s in ("a","b")]
    visible = {certificate: {"citation":certificate,"version":1,"content":"证书仍有效。"+"记录"*2500},
               gateway: {"citation":gateway,"version":2,"content":"请核对网关策略。"}}
    kb=HybridKnowledge(store)
    monkeypatch.setattr(kb,"citation",lambda p,cid: visible[cid])
    monkeypatch.setattr(kb,"validate_citations",lambda p,ids:{c:visible[c] for c in ids if c in visible})
    paused=False
    seen_after_restart=[]
    async def choose(**request):
        nonlocal paused
        reads=tool_results(request["messages"])
        if paused:
            seen_after_restart.append(deepcopy(request["messages"]))
        if not reads:
            return call("read_knowledge_citation","cert",citation=certificate)
        if reads[-1][1].get("is_error"):
            return response("当前无法核验这条资料")
        if len(reads)==1:
            return call("read_knowledge_citation","gateway",citation=gateway)
        projected=json.loads(reads[0][1]["content"])
        assert "证书仍有效" in projected["excerpt"]
        if not paused:
            paused=True
            raise asyncio.CancelledError()
        return response(f"证书仍有效 [{certificate}]，下一步核对网关策略 [{gateway}]")
    client=SimpleNamespace(messages=SimpleNamespace(create=AsyncMock(side_effect=choose)),close=AsyncMock(),
                           context_window_tokens=12300)
    agent=runtime.DeskAgent(store,kb,client)
    run,_=store.create_run(USER,"继续核对证书和网关","restore-knowledge-cut")
    try:
        with pytest.raises(asyncio.CancelledError):
            await agent.execute(USER,run["id"])
        checkpoint=store.load_checkpoint(USER,run["id"])
        assert checkpoint["turn_compaction"]["first_kept_tool_ids"]==["gateway"]
        if withdraw:
            del visible[certificate]
        store.resume(USER,run["id"])
        await agent.execute(USER,run["id"])
        final=store.get_run(USER,run["id"])
        assert final["status"]=="completed"
        assert ("证书仍有效" in final["answer"]) is not withdraw
        assert ("证书仍有效" in encode(seen_after_restart)) is not withdraw
        assert len(tool_results(seen_after_restart[0])) == (0 if withdraw else 2)
    finally:
        await agent.close()


@pytest.mark.asyncio
async def test_specialist_continues_vpn_investigation_without_rechecking_certificate(store,monkeypatch,record_property):
    from agents.agent_orchestrator import Request
    from agents.tools import AgentToolSpec
    from resolvedesk.roles import ITTechnicalAgent, build_it_tools
    from resolvedesk.working_set import PAGE_TOOL
    monkeypatch.delenv("RESOLVEDESK_CONTEXT_WINDOW",raising=False)
    actions=[]
    name="mcp_read_vpn"
    def inspect(req,args):
        section=args["section"]
        actions.append(section)
        return {
            "certificate":{"audit":"证书事件"*2400,"valid":True,"ruled_out":["证书过期"]},
            "client_log":{"error_code":"ERR-710","next_step":"gateway_policy"},
            "gateway_policy":{"status":"策略等待同步"},
        }[section]
    spec=AgentToolSpec(name,"读取指定 VPN 诊断记录",{"type":"object","properties":{"section":{"type":"string"}},
                       "required":["section"]},inspect,("technical",),True)
    services=SimpleNamespace(store=store,knowledge=HybridKnowledge(store),external_tools=lambda role:{name:spec})
    run,_=store.create_run(USER,"VPN 连不上，只读排查，保留日志。","vpn-memory")
    sizes=[]
    async def choose(**packet):
        sizes.append(request_bytes(packet["system"],packet["messages"],packet.get("tools",[])))
        seen={c["id"]:json.loads(out["content"]) for c,out in tool_results(packet["messages"])}
        if not seen:
            return call(name,"cert",section="certificate")
        if "log" not in seen:
            return call(name,"log",section="client_log")
        cert=seen["cert"]
        facts=cert.get("observed_fields",cert)
        if not facts.get("valid") or "证书过期" not in facts.get("ruled_out",[]):
            return call(PAGE_TOOL,"cert-again",tool_use_id="cert",version=cert["version"],offset=0,find='"valid"')
        if "policy" not in seen:
            return call(name,"policy",section=seen["log"]["next_step"])
        assert packet["tool_choice"]=={"type":"none"}
        return response(seen["log"]["error_code"]+"，"+seen["policy"]["status"])
    client=SimpleNamespace(messages=SimpleNamespace(create=AsyncMock(side_effect=choose)),context_window_tokens=12500)
    specialist=ITTechnicalAgent(client,"local")
    specialist.set_shared_tools(build_it_tools(services)|{name:spec})
    req=Request("VPN 连不上，只读排查，保留日志。",USER.user,run["id"],principal=USER,executing_role="technical")
    result=await specialist._call_llm(req)
    assert result.content=="ERR-710，策略等待同步" and actions==["certificate","client_log","gateway_policy"]
    assert len(sizes)==4
    record_property("specialist_model_calls",len(sizes))
    record_property("observed_tool_order",",".join(actions))
