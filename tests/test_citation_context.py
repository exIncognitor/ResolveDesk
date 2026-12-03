import json
from types import SimpleNamespace

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import McpError

from knowledge_fixtures import publish_fixture
from resolvedesk.retrieval import HybridKnowledge
from resolvedesk.roles import build_it_tools
from test_current_mcp import environment
from test_database_backends import postgres_store
from test_knowledge_governance import change, knowledge
from test_resolvedesk import FOREIGN, SUPPORT, USER


def manual(kb):
    paragraphs = [f"stage{i} " + ("模拟设备说明。" * 68) for i in range(6)]
    content = "# 安装\n" + "\n\n".join(paragraphs) + "\n\n# 安装\n同名的另一节，不应混入。\n"
    publish_fixture(kb,SUPPORT,"long-guide","模拟设备手册",content)
    hit = kb.search(USER,"stage3",mode="bm25")["items"][0]
    return content,hit["citation"]


def check_window(kb):
    original, citation = manual(kb)
    context = kb.citation_context(USER,citation)
    assert context["more_before"] and context["more_after"]
    assert context["anchor"] == citation == context["items"][1]["citation"]
    assert [r["content"].split()[0] for r in context["items"]] == ["stage2","stage3","stage4"]
    for r in context["items"]:
        assert r["content"] == original[r["start"]:r["end"]]
        assert r["version"] == context["version"]
    tail = kb.citation_context(USER,context["items"][-1]["citation"],2)
    assert not tail["more_after"] and tail["items"][-1]["content"].startswith("stage5")
    with pytest.raises(KeyError):
        kb.citation_context(FOREIGN,citation)
    return citation


def test_version_replacement_invalidates_window(knowledge):
    citation = check_window(knowledge)
    publish_fixture(knowledge,SUPPORT,"long-guide","模拟设备手册","# 安装\n更新指引。")
    with pytest.raises(KeyError):
        knowledge.citation_context(USER,citation)


@pytest.mark.services
def test_postgres_context_uses_published_chronological_neighbors(postgres_store):
    check_window(HybridKnowledge(postgres_store))


def test_withdrawal_between_anchor_read_and_delivery(knowledge,monkeypatch):
    _,citation = manual(knowledge)
    validate = knowledge.validate_citations
    def withdraw(p,ids):
        if len(ids)>1:
            change(knowledge,action="withdraw",doc="long-guide")
        return validate(p,ids)
    monkeypatch.setattr(knowledge,"validate_citations",withdraw)
    with pytest.raises(KeyError):
        knowledge.citation_context(USER,citation)


@pytest.mark.asyncio
async def test_authenticated_http_mcp_and_specialist_share_context_contract(environment):
    store,kb,_,services,app = environment
    _,citation = manual(kb)
    private = next(r["citation"] for r in kb.search(USER,"VPN",mode="bm25")["items"] if r["document_id"]=="alice-private")
    run,_ = store.create_run(USER,"查看资料","context-read")
    req = SimpleNamespace(principal=USER,conv_id=run["id"],authorized_sources={})
    handler=build_it_tools(services)["read_knowledge_citation"].handler
    expected=await handler(req,{"citation":citation,"context_radius":1})
    assert set(req.authorized_sources)=={r["citation"] for r in expected["items"]}
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app),base_url="http://localhost",
                                     headers={"Authorization":"Bearer alice"}) as http:
            assert (await http.get(f"/knowledge/citations/{citation}/context")).json()==expected
            assert (await http.get(f"/knowledge/citations/{citation}/context?radius=3")).status_code==422
            async with streamable_http_client("http://localhost/mcp/knowledge/",http_client=http) as (rd,wr,_):
                async with ClientSession(rd,wr) as session:
                    await session.initialize()
                    read=await session.read_resource("resolvedesk://knowledge/context/"+citation)
                    assert json.loads(read.contents[0].text)==expected
                    http.headers["Authorization"]="Bearer bob"
                    assert (await http.get(f"/knowledge/citations/{private}/context")).status_code==404
                    with pytest.raises(McpError):
                        await session.read_resource("resolvedesk://knowledge/context/"+private)
