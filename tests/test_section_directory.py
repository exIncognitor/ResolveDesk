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
from test_manual_sections import guide
from test_resolvedesk import FOREIGN, OTHER, SUPPORT, USER
from tools.prepare_pdf_manual import Manual


def test_explicit_selectors_and_same_name_preserve_source_identity(knowledge):
    text, _ = guide(knowledge)
    def entries(selector):
        return section_directory(knowledge, USER, "section-guide", selector)["items"]
    numbered, = entries("2.2")
    assert entries("第 ２．２ 节") == entries("§2.2") == [numbered]
    assert entries("handoff") == entries("2.2 Handoff") == entries("2 Support / 2.2 Handoff") == [numbered]
    assert entries("2.20") == []
    homonyms = entries("operation")
    assert [item["opens_heading"] for item in homonyms] == ["2.1 Arrival", "2.2 Handoff"]
    assert entries("2 Support / 2.2 Handoff / Operation") == homonyms[1:]
    for item in homonyms:
        hit = knowledge.citation(USER, item["citation"])
        assert hit["start"] == item["start"] and text[hit["start"]:hit["end"]] == hit["content"]
    page = knowledge.sections.read(USER, numbered["citation"])
    assert page["heading"] == numbered["title"] and "receipt" in "".join(i["content"] for i in page["items"])


def test_versioned_paging_and_private_manual(knowledge):
    content = "\n".join(f"# Topic {i}\nNote {i}." for i in range(25))
    publish_fixture(knowledge, SUPPORT, "private", "Private manual", content, visibility="private")
    first = section_directory(knowledge, SUPPORT, "private")
    assert first["total"] == 25 and first["next_offset"] == 20
    second = section_directory(knowledge, SUPPORT, "private", offset=20, version=first["version"])
    assert second["next_offset"] is None and len(second["items"]) == 5
    assert len({x["citation"] for x in [*first["items"], *second["items"]]}) == 25
    for actor in (USER, OTHER, FOREIGN):
        with pytest.raises(KeyError):
            section_directory(knowledge, actor, "private")
    with pytest.raises(ValueError):
        section_directory(knowledge, SUPPORT, "private", offset=20)
    publish_fixture(knowledge, SUPPORT, "private", "New revision", content + "\nchanged", visibility="private")
    with pytest.raises(KeyError):
        section_directory(knowledge, SUPPORT, "private", offset=20, version=first["version"])


@pytest.mark.parametrize("unknown", ["2.2 Absent", "2.2 Repeated", "Appendix"])
def test_chapter_layout_stops_at_uncertain_or_unreadable_boundaries(knowledge, unknown):
    manual = Manual("example", ["2.1 Reset\nFirst condition.", "Second condition.",
                                "2.2 Repeated\n2.2 Repeated\nNext subject.", "After unknown.",
                                "2.3 Check\nBefore scan.", "", "After scan."],
                    {1: {"2.1 reset"}, 3: {unknown.casefold()}, 5: {"2.3 check"}})
    publish_fixture(knowledge, SUPPORT, "numbered", "Manual", manual.numbered_chapters())
    def read(number):
        hit, = section_directory(knowledge, USER, "numbered", number)["items"]
        return "".join(x["content"] for x in knowledge.sections.read(USER, hit["citation"])["items"])
    reset = read("2.1")
    assert "First condition." in reset and "Second condition." in reset and "PDF p. 2" in reset
    assert "Next subject." not in reset and "After unknown." not in reset
    check = read("2.3")
    assert "Before scan." in check and "After scan." not in check


@pytest.mark.parametrize("selector", [None, "missing"])
def test_withdrawal_while_reading_cached_outline_hides_matches_and_counts(knowledge, monkeypatch, selector):
    guide(knowledge)
    section_directory(knowledge, USER, "section-guide")
    outline = knowledge.sections.outline
    def withdraw(*args):
        value = outline(*args)
        change(knowledge, doc="section-guide", action="withdraw")
        return value
    monkeypatch.setattr(knowledge.sections, "outline", withdraw)
    with pytest.raises(KeyError):
        section_directory(knowledge, USER, "section-guide", selector)


@pytest.mark.asyncio
async def test_rest_mcp_and_specialist_open_exact_number_before_reading_evidence(environment):
    store, kb, _, services, app = environment
    guide(kb)
    run, _ = store.create_run(USER, "请看手册 2.2 节", "find-section")
    req = SimpleNamespace(principal=USER, conv_id=run["id"], authorized_sources={})
    tools = build_it_tools(services)
    args = {"document_id": "section-guide", "heading": "2.2"}
    result = await tools["find_manual_sections"].handler(req, args)
    assert not req.authorized_sources
    hit, = result["items"]
    read = await tools["read_knowledge_citation"].handler(req, {"citation": hit["citation"], "section": True})
    assert read["heading"] == "2.2 Handoff" and hit["citation"] in req.authorized_sources
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://localhost",
                                     headers={"Authorization": "Bearer alice"}) as http:
            url = "/knowledge/documents/section-guide/sections"
            assert (await http.get(url, params={"heading": "2.2"})).raise_for_status().json() == result
            assert (await http.get(url, headers={"Authorization": "Bearer foreign"})).status_code == 404
            async with streamable_http_client("http://localhost/mcp/knowledge/", http_client=http) as (rd, wr, _):
                async with ClientSession(rd, wr) as session:
                    await session.initialize()
                    found = await session.call_tool("find_manual_sections", args)
                    assert not found.isError and json.loads(found.content[0].text) == result
                    part = await session.read_resource("resolvedesk://knowledge/sections/" + hit["citation"])
                    assert json.loads(part.contents[0].text) == read
