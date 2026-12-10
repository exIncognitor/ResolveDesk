from unittest.mock import AsyncMock

import pytest

from resolvedesk.agent import DeskAgent
from resolvedesk.dependency_lookup import lookup_owner
from resolvedesk.intent import ITIntentRecognizer
from resolvedesk.retrieval import HybridKnowledge, LocalEmbedding, BROAD_HYBRID_RRF_K, rrf
from resolvedesk.services import DeskServices
from resolvedesk.store import Store
from test_it_execution import model_for
from test_resolvedesk import FakeEmbedding
from tools.audit_dependency_lookup import SUPPORT, EMPLOYEE, publish, change, SYSTEMS, ROOT


@pytest.mark.parametrize("text,label",[
    ("VPN报809但浏览器上网正常，要先检查什么？","vpn_failure"),
    ("查询我的工单状态","ticket_status"), ("请帮我核对本人名下资产列表","asset_lookup"),
    ("VPN 报 691，但还要申请权限",None), ("为什么手册里写 VPN 报 691",None),
    ("不要查询我的工单状态",None), ("再多七天",None),
])
def test_fast_path_requires_complete_single_request(text,label):
    assert ITIntentRecognizer.shortcuts(text,[{"role":"user","content":text,"seq":1}],{"domain":"general"})==label
    assert ITIntentRecognizer.shortcuts(text,[{"role":"assistant","content":"请补充"}],{}) is None
    assert ITIntentRecognizer.shortcuts(text,[],{"domain":"device_service"}) is None


@pytest.mark.parametrize("text,expected",[
    ("同楼层多台机器突然无法联网，需要人工升级",True),
    ("不是VPN的问题，多台电脑无法上网",True),
    ("不是多台机器无法联网，是我个人的 VPN 超时",False),
    ("如果整个办公区都断网，该怎么办？",False),
    ("同楼层只有一台电脑无法上网",False),
    ("手册上写了多台机器无法联网",False),
    ("整个办公区断网了，现在已经恢复",False)])
def test_incident_requires_observed_scope(text,expected):
    assert ITIntentRecognizer.incident(text)==expected


@pytest.mark.asyncio
@pytest.mark.parametrize("withdraw",[False,True])
async def test_real_agent_composes_both_published_sources(tmp_path,withdraw):
    store=Store(tmp_path/"two.sqlite3")
    kb=HybridKnowledge(store,FakeEmbedding())
    publish(kb,SUPPORT,"portal","北园门户网关","北园门户依赖网关：GW-CRANE。")
    publish(kb,SUPPORT,"registry","组件登记","GW-CRANE 的维护团队：接入值班组。")
    model=model_for(fine=("dns_failure",))
    services=DeskServices(store,kb,model,mcp_configs=[])
    agent=DeskAgent(store,kb,model,services)
    try:
        validate=agent._validate_sources
        async def revoke_before_delivery(p,sources):
            change(kb,SUPPORT,"registry","withdraw")
            await validate(p,sources)
        if withdraw:agent._validate_sources=revoke_before_delivery
        run,_=store.create_run(EMPLOYEE,"北园门户依赖的网关由哪个组维护？","two-hop")
        await agent.execute(EMPLOYEE,run["id"])
        final=store.get_run(EMPLOYEE,run["id"])
        event=next(e["payload"] for e in store.events(EMPLOYEE,run["id"]) if e["kind"]=="diagnostic_retrieval")
        if withdraw:
            assert final["status"]=="awaiting_input" and "接入值班组" not in final["answer"]
            assert event["steps"]==["source_changed_before_delivery"] and event["citations"]==[]
            return
        assert final["status"]=="completed" and "接入值班组" in final["answer"]
        assert "dependency_lookup" in event["steps"] and len(event["citations"])==2
        assert all(c in final["answer"] for c in event["citations"])
    finally:
        await agent.close()
        store.close()


@pytest.mark.asyncio
async def test_conflicting_owner_cannot_reach_composition():
    base=dict(publication={"metadata":{"material_type":"technical_reference"}},start=0)
    rows=[base|dict(content=text,document_id=str(i),citation=str(i)) for i,text in enumerate(
        ["北园门户依赖网关：GW-CRANE。","GW-CRANE 的维护团队：甲组。","GW-CRANE 的维护团队：乙组。"])]
    search,verify=AsyncMock(),AsyncMock()
    result=await lookup_owner("北园门户依赖的网关谁负责",rows,search,verify,lambda r:True,"缺少依据")
    assert result[:3]==("awaiting_input","缺少依据",[])
    search.assert_not_called()
    verify.assert_not_called()


def test_broad_rrf_protects_single_channel_leader():
    # Common chunk at ranks 12 and 12 defeats rank one under k=60.
    channels=[list(range(12)),list(range(20,31))+[11]]
    assert rrf(channels,60)[0][0]==11
    assert rrf(channels,BROAD_HYBRID_RRF_K)[0].index(0)<rrf(channels,BROAD_HYBRID_RRF_K)[0].index(11)


@pytest.mark.asyncio
async def test_second_query_runs_through_the_service_and_delivers_both_sources(tmp_path,monkeypatch):
    path=ROOT/"data/models/multilingual-e5-small"
    if not (path/"model_quantized.onnx").is_file():
        pytest.skip("Offline model not installed")
    monkeypatch.setenv("RESOLVEDESK_RETRIEVAL_POLICY","adaptive")
    store=Store(tmp_path/"full-join.sqlite3")
    kb=HybridKnowledge(store,LocalEmbedding(path))
    model=model_for(fine=("dns_failure",))
    services=DeskServices(store,kb,model,mcp_configs=[])
    agent=DeskAgent(store,kb,model,services)
    try:
        for i,(app,key,team) in enumerate(SYSTEMS):
            publish(kb,SUPPORT,"app-"+app,app+" 接入拓扑",f"{app}依赖网关：{key}。")
            publish(kb,SUPPORT,"owner-"+key,"组件登记 "+key,f"{key} 的维护团队：{team}。")
            publish(kb,SUPPORT,"notes-"+str(i),app+" 网关使用说明",f"{app} 的网关维护窗口请查看公告，本文没有维护人员名册。")
        app,key,team=SYSTEMS[1]
        q=f"{app}依赖的网关由哪个团队维护？"
        run,_=store.create_run(EMPLOYEE,q,"real-second-query")
        await agent.execute(EMPLOYEE,run["id"])
        final=store.get_run(EMPLOYEE,run["id"])
        assert final["status"]=="completed" and team in final["answer"]
        event=next(e["payload"] for e in store.events(EMPLOYEE,run["id"]) if e["kind"]=="diagnostic_retrieval")
        assert event["steps"]==["dependency_lookup","search_by_dependency","answer"]
        assert {kb.citation(EMPLOYEE,c)["document_id"] for c in event["citations"]}=={"app-"+app,"owner-"+key}
    finally:
        await agent.close()
        store.close()
