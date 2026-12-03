import json
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from knowledge_fixtures import publish_fixture
from resolvedesk.roles import build_it_tools
from test_current_mcp import environment
from test_knowledge_governance import change, knowledge
from test_resolvedesk import FOREIGN, SUPPORT, USER


def guide(kb):
    long_text = "\n\n".join(f"记录段落{i} " + "保留设备型号和检查时间。" * 38 for i in range(8))
    text = ("## 2 Support\nParent.\n## 2.1 Arrival\nBefore.\n## Syntax\nOPEN.\n"
            "## Operation\nFirst procedure.\n## 2.2 Handoff\nSecond procedure.\n"
            "## Syntax\nCLOSE.\n## Operation\nThe handoff is only complete after a receipt.\n"
            + long_text + "\n## 2.3 Return\nDo not include this in handoff.")
    publish_fixture(kb,SUPPORT,"section-guide","模拟维护手册",text)
    with kb.store.db() as db:
        rows = list(db.execute("SELECT id,content FROM chunks WHERE document_id=? ORDER BY start",("section-guide",)))
    key = lambda fragment: next("C-"+r["id"] for r in rows if fragment in r["content"])
    return text,key


def test_hit_deep_inside_flat_section_opens_at_start_and_pages_exact_source(knowledge):
    source, key = guide(knowledge)
    hit = key("only complete")
    page = knowledge.sections.read(USER,hit)
    assert page["heading"]=="2.2 Handoff" and page["next_cursor"]
    items=list(page["items"])
    while page["next_cursor"]:
        page=knowledge.sections.read(USER,hit,page["next_cursor"])
        items.extend(page["items"])
    assert len({r["citation"] for r in items})==len(items)>6
    assert "".join(r["content"] for r in items)==source[source.index("## 2.2"):source.index("## 2.3")]
    assert all(r["content"]==source[r["start"]:r["end"]] for r in items)
    with pytest.raises(KeyError):
        knowledge.sections.read(USER,hit,key("First procedure"))
    with pytest.raises(KeyError):
        knowledge.sections.read(FOREIGN,hit)


def test_markdown_subtrees_same_titles_and_code_fences(knowledge):
    text="# Start / Setup\nalpha\n## Child\n```text\n# Not a heading\n```\ninside\n# Start / Setup\nomega\n"
    publish_fixture(knowledge,SUPPORT,"ordinary","Fixture",text)
    for query, expected in [("alpha",text[:text.rindex("# Start")]),("omega",text[text.rindex("# Start"):])]:
        citation=knowledge.search(USER,query,1,mode="bm25")["items"][0]["citation"]
        page=knowledge.sections.read(USER,citation)
        assert page["heading"]=="Start / Setup"
        assert "".join(r["content"] for r in page["items"])==expected


def test_withdrawal_during_cached_section_page_returns_no_text(knowledge):
    _,key=guide(knowledge)
    hit=key("only complete")
    page=knowledge.sections.read(USER,hit)
    validate=knowledge.validate_citations
    def withdraw(p,ids):
        if len(ids)>1:
            change(knowledge,action="withdraw",doc="section-guide")
        return validate(p,ids)
    with patch.object(knowledge,"validate_citations",side_effect=withdraw),pytest.raises(KeyError):
        knowledge.sections.read(USER,hit,page["next_cursor"])


@pytest.mark.asyncio
async def test_employee_http_specialist_and_mcp_agree_on_both_section_pages(environment):
    store,kb,_,services,app=environment
    _,key=guide(kb)
    hit=key("only complete")
    run,_=store.create_run(USER,"查看手册章节","manual-section")
    req=SimpleNamespace(principal=USER,conv_id=run["id"],authorized_sources={})
    handler=build_it_tools(services)["read_knowledge_citation"].handler
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app),base_url="http://localhost",
                                     headers={"Authorization":"Bearer alice"}) as http:
            async with streamable_http_client("http://localhost/mcp/knowledge/",http_client=http) as (rd,wr,_):
                async with ClientSession(rd,wr) as session:
                    await session.initialize()
                    cursor=None
                    for _ in range(2):
                        args={"citation":hit,"section":True}
                        if cursor: args["cursor"]=cursor
                        result=await handler(req,args)
                        response=await http.get(f"/knowledge/citations/{hit}/section",params={"cursor":cursor} if cursor else {})
                        response.raise_for_status()
                        assert response.json()==result
                        resource=await session.read_resource("resolvedesk://knowledge/sections/"+hit+("/"+cursor if cursor else ""))
                        assert json.loads(resource.contents[0].text)==result
                        assert all(i["citation"] in req.authorized_sources for i in result["items"])
                        cursor=result["next_cursor"]
