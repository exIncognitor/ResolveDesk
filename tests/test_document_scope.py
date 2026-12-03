"""Document-restricted retrieval across caches, native search, fallbacks, HTTP and MCP."""
import json
from unittest.mock import patch

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from knowledge_fixtures import publish_fixture
from resolvedesk.reliable_retrieval import ReliableRetrieval
from resolvedesk.retrieval import HybridKnowledge
from test_chroma_projection import vectors
from test_current_mcp import environment
from test_database_backends import postgres_store
from test_it_execution import expert_context
from test_knowledge_governance import change
from test_redis_coordination import cache
from test_resolvedesk import FakeEmbedding, SUPPORT, USER, response
from tooling.tool_manager import MCPToolManager


@pytest.mark.asyncio
async def test_document_restriction_over_http_and_mcp(environment):
    _, kb, model, _, app = environment
    query = {"query":"VPN", "top_k":5, "mode":"hybrid"}
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app),base_url="http://localhost",
                                     headers={"Authorization":"Bearer alice"}) as client:
            for doc, ids in [(None,{"shared","alice-private"}),("shared",{"shared"}),("alice-private",{"alice-private"}),
                             ("bob-private",set()),("absent",set()),("foreign",set())]:
                params = dict(query,document_id=doc) if doc else query
                result = (await client.post("/knowledge/search",json=params)).raise_for_status().json()
                assert {i["document_id"] for i in result["items"]} == ids
            async with streamable_http_client("http://localhost/mcp/knowledge/",http_client=client) as (rd,wr,_):
                async with ClientSession(rd,wr) as session:
                    await session.initialize()
                    for doc, expected in [("shared",["shared"]),("bob-private",[])]:
                        reply = await session.call_tool("search_local_knowledge",dict(query,document_id=doc))
                        assert not reply.isError
                        assert [i["document_id"] for i in json.loads(reply.content[0].text)["results"]] == expected
            change(kb,action="withdraw",doc="shared")
            result = (await client.post("/knowledge/search",json=dict(query,document_id="shared"))).raise_for_status()
            assert result.json()["items"] == []
    model.messages.create.assert_not_called()


@pytest.mark.asyncio
async def test_professional_node_limits_followup_to_recalled_document(environment):
    store, kb, model, _, app = environment
    publish_fixture(kb,SUPPORT,"repair","设备维修流程","设备维修手册：提交维修申请时记录资产编号。")
    publish_fixture(kb,SUPPORT,"repair-cost","设备维修费用","设备维修费用核对规则。")
    calls = []
    async def generate(**kwargs):
        prompt = kwargs.get("system","")
        if prompt.startswith("你是企业IT意图分析器"):
            return response('{"fine_intents":["device_policy"],"confidence":0.98,"urgency":1}')
        if "tools" not in kwargs:
            return response("[]")
        if prompt.startswith("你是ResolveDesk只读IT专业节点"):
            last = kwargs["messages"][-1]["content"]
            if isinstance(last,list):
                data = json.loads(last[0]["content"])
                calls.append(data)
                return response("记录资产编号 ["+data["items"][0]["citation"]+"]")
            evidence = expert_context(kwargs)["evidence"]
            doc = next(i["document_id"] for i in evidence if i["title"]=="设备维修流程")
            return response(tool="search_knowledge_base",args={"query":"设备维修","document_id":doc})
        return response("记录资产编号 ["+calls[0]["items"][0]["citation"]+"]")
    model.messages.create.side_effect=generate
    async with app.router.lifespan_context(app):
        run,_ = store.create_run(USER,"设备维修流程手册里要求记录什么？","document-scope-chat")
        await app.state.agent.execute(USER,run["id"])
        final = store.get_run(USER,run["id"])
        assert final["status"]=="completed" and len(calls)==1
        assert [r["document_id"] for r in calls[0]["items"]]==["repair"]
        assert calls[0]["items"][0]["citation"] in final["answer"]


@pytest.mark.services
@pytest.mark.asyncio
async def test_chroma_filter_and_cache_isolation_through_outage(postgres_store,vectors,cache):
    kb = HybridKnowledge(postgres_store, FakeEmbedding(), vectors)
    for key in ("north","south"):
        publish_fixture(kb,SUPPORT,key,"VPN 故障手册","VPN 连接超时处理规则 "+key)
    manager = MCPToolManager(api_key="offline")
    service = ReliableRetrieval(kb,None,manager,cache)
    async def search(doc):
        return await service.search(USER,"VPN",optimize=False,document_id=doc)
    try:
        with patch.object(vectors,"search",wraps=vectors.search) as native:
            for doc in ("north","south"):
                result = await search(doc)
                assert not result["degraded"] and {i["document_id"] for i in result["items"]}=={doc}
                assert native.call_args.kwargs["document_ids"] == [doc]
        service.cache.clear()
        assert (await search("north"))["cache_layer"] == "redis"
        with patch.object(vectors,"search",side_effect=ConnectionError("synthetic outage")):
            result = await service.search(USER,"VPN 连接",optimize=False,document_id="south")
            assert result["degraded"] and result["effective_mode"]=="bm25"
            assert [i["document_id"] for i in result["items"]] == ["south"]
        change(kb,action="withdraw",doc="north")
        assert not (await search("north"))["items"]
        assert [i["document_id"] for i in (await search("south"))["items"]] == ["south"]
    finally:
        await manager._client.close()
        await cache.close()
