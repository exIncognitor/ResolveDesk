import json
from types import SimpleNamespace

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from knowledge_fixtures import publish_fixture
from resolvedesk.roles import build_it_tools
from resolvedesk.section_directory import section_directory
from test_current_mcp import environment
from test_knowledge_governance import change, knowledge
from test_resolvedesk import FOREIGN, SUPPORT, USER


GUIDE = ("# Client\n## (266) SQLITE_IOERR_READ\nRecord read failure.\n"
         "## SQLITE_IOERR_WRITE (778)\nWrite failure, distinct from SQLITE_IOERR_READ.\n"
         "## Bit 2 SLEEPDEEP\nSleep mode flag.\n"
         "# Service\n## 266 Troubleshooting\nMention SQLITE_IOERR_READ, including variants.\n"
         "## (266) SERVICE_FAILED\nDifferent component.\n"
         "## Compare SQLITE_IOERR_READ (266) with other errors\nDiscussion.\n")


def test_lookup_keeps_aliases_distinct_from_prose_and_section_numbers(knowledge):
    kb = knowledge
    publish_fixture(kb, SUPPORT, "manual", "Manual", GUIDE)
    def titles(selector):
        return [h["path"] for h in section_directory(kb, USER, "manual", selector)["items"]]
    assert titles("sqlIte_ioerr_read") == ["Client / (266) SQLITE_IOERR_READ"]
    assert titles("错误码：２６６") == ["Client / (266) SQLITE_IOERR_READ","Service / (266) SERVICE_FAILED"]
    assert titles("266") == ["Service / 266 Troubleshooting"]
    assert titles("result code 778") == ["Client / SQLITE_IOERR_WRITE (778)"]
    assert titles("SLEEPDEEP") == ["Client / Bit 2 SLEEPDEEP"]
    assert not titles("SQLITE_IOERR") and not titles("错误码 2") and not titles("发生了错误码 266 应该怎么修")
    old = section_directory(kb, USER, "manual", "SQLITE_IOERR_READ")
    with pytest.raises(KeyError):
        section_directory(kb, FOREIGN, "manual", "错误码 266")
    change(kb, doc="manual", action="withdraw")
    with pytest.raises(KeyError):
        section_directory(kb, USER, "manual", "错误码 266", version=old["version"])


@pytest.mark.asyncio
async def test_employee_http_specialist_and_mcp_return_only_current_definitions(environment):
    store, kb, _, services, app = environment
    publish_fixture(kb, SUPPORT, "manual", "Manual", GUIDE)
    run, _ = store.create_run(USER, "查错误码 778", "code-directory")
    req = SimpleNamespace(principal=USER,conv_id=run["id"],authorized_sources={})
    args = {"document_id":"manual", "heading":"错误码 778"}
    tools = build_it_tools(services)
    found = await tools["find_manual_sections"].handler(req,args)
    hit, = found["items"]
    assert not req.authorized_sources
    section = await tools["read_knowledge_citation"].handler(req,{"citation":hit["citation"],"section":True})
    assert section["heading"] == "SQLITE_IOERR_WRITE (778)" and hit["citation"] in req.authorized_sources
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://localhost",
                                     headers={"Authorization":"Bearer alice"}) as http:
            endpoint = "/knowledge/documents/manual/sections"
            assert (await http.get(endpoint,params={"heading":args["heading"]})).raise_for_status().json() == found
            async with streamable_http_client("http://localhost/mcp/knowledge/",http_client=http) as (rd,wr,_):
                async with ClientSession(rd,wr) as session:
                    await session.initialize()
                    record = await session.call_tool("find_manual_sections",args)
                    assert not record.isError and json.loads(record.content[0].text) == found
                    text = await session.read_resource("resolvedesk://knowledge/sections/"+hit["citation"])
                    assert json.loads(text.contents[0].text) == section


@pytest.mark.asyncio
async def test_selected_manual_routes_literal_search_without_embedding_or_model(environment, monkeypatch):
    _, kb, _, services, app = environment
    publish_fixture(kb, SUPPORT, "manual", "Manual", GUIDE)
    def unexpected(*args, **kwargs):
        pytest.fail("Literal definition search unexpectedly called an embedding or chat model")
    monkeypatch.setattr(kb.embedding, "embed", unexpected)
    monkeypatch.setattr(services.retrieval, "_model_json", unexpected)
    for optimize in (True, False):
        response = await services.search(USER, "错误码 778", optimize=optimize, document_id="manual")
        assert response["effective_mode"] == "definition_directory" and response["evidence_sufficient"]
        assert response["queries"] == ["错误码 778"] and response["optimization_plan"] == "exact_definition"
        item, = response["items"]
        assert item["channel_ranks"] == {"directory":1} and item["cosine"] is None
        assert item["section"].endswith("SQLITE_IOERR_WRITE (778)")
    dup = await services.search(USER, "错误码 266", top_k=1, document_id="manual")
    assert len(dup["items"]) == 1 and dup["definition_matches"] == 2 and not dup["evidence_sufficient"]
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://localhost",
                                     headers={"Authorization":"Bearer alice"}) as http:
            body = {"document_id":"manual","query":"SQLITE_IOERR_READ"}
            response = (await http.post("/knowledge/search",json=body)).raise_for_status().json()
            assert response["effective_mode"] == "definition_directory" and len(response["items"]) == 1
            assert "Record read failure." in response["items"][0]["content"]
            change(kb, doc="manual", action="withdraw")
            response = (await http.post("/knowledge/search",json=body)).raise_for_status().json()
            assert not response["items"] and not response.get("definition_matches")


def test_regular_search_and_figure_scope_stay_on_requested_channel(knowledge):
    publish_fixture(knowledge, SUPPORT, "manual", "Manual", GUIDE)
    for query, options in [
        ("SQLITE_IOERR_READ", {}),
        ("Why did I get SQLITE_IOERR_READ?", {"document_id":"manual"}),
        ("UNKNOWN_CODE", {"document_id":"manual"}),
        ("SQLITE_IOERR_READ", {"document_id":"manual","mode":"bm25"}),
        ("SQLITE_IOERR_READ", {"document_id":"manual","mode":"vector"}),
        ("SQLITE_IOERR_READ", {"document_id":"manual","figure_only":True})]:
        res = knowledge.search(USER, query, **options)
        assert res.get("effective_mode") != "definition_directory"
        assert all("directory" not in hit["channel_ranks"] for hit in res["items"])


def test_only_a_heading_is_insufficient_for_an_answer(knowledge):
    publish_fixture(knowledge, SUPPORT,"short","Manual","## (2) APP_FAILURE\n## Other\nOther text.")
    result = knowledge.search(USER,"错误码 2",document_id="short")
    assert result["effective_mode"] == "definition_directory" and not result["evidence_sufficient"]
