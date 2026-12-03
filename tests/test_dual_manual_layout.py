import json
from pathlib import Path

import pytest

from resolvedesk.eval_models import EvalDataset
from resolvedesk.eval_sandbox import EvalSandbox, freeze
from resolvedesk.eval_state import EvalState
from resolvedesk.section_directory import section_directory
from test_current_api_cli import api
from test_knowledge_governance import change, knowledge, metadata
from test_resolvedesk import FOREIGN, SUPPORT, USER
from tools.prepare_pdf_manual import Manual, prepare_upload


def document():
    pages = ["１．１ 维修\n检查😀", "继续\n" + "规则。\n" * 1800,
             "1.2 归还\n下一节", "", "无文字页之后"]
    manual = Manual("fixture", pages, {1: {"1.1 维修"}, 3: {"1.2 归还"}})
    doc, = json.loads(prepare_upload(manual, "guide", "指南", True))
    assert doc["content"] == manual.markdown()
    assert len(doc["chapter_ranges"]) == 2 and "１．１" in doc["content"]
    for r in doc["chapter_ranges"]:
        text = doc["content"][r["start"]:r["end"]]
        assert "无文字页之后" not in text
    return doc | {"visibility": "tenant", "metadata": metadata()}


def test_full_chapter_and_physical_page_have_distinct_bounds(api):
    _, kb, _, client = api
    doc = document()
    client.post("/knowledge/documents", json=doc).raise_for_status()
    employee = {"Authorization": "Bearer user-api"}
    directory = "/knowledge/documents/guide/sections"
    assert client.get(directory, headers=employee).status_code == 404
    change(kb, doc="guide")
    def anchor(q):
        return client.get(directory, headers=employee, params={"heading": q}).raise_for_status().json()["items"][0]["citation"]
    citation = anchor("1.1")
    path = "/knowledge/citations/" + citation + "/section"
    first = client.get(path, headers=employee).raise_for_status().json()
    cursor = first["next_cursor"]
    assert cursor and first["end"] == doc["chapter_ranges"][0]["end"]
    assert kb.sections.read(USER, anchor("PDF p. 1"))["end"] < first["end"]
    parts = list(first["items"])
    while first["next_cursor"]:
        first = client.get(path, headers=employee, params={"cursor": first["next_cursor"]}).raise_for_status().json()
        parts.extend(first["items"])
    assert "".join(p["content"] for p in parts) == doc["content"][first["start"]:first["end"]]
    assert client.post("/knowledge/documents", json=doc).raise_for_status().json()["version"] == first["version"]
    assert anchor("1.1") == citation
    with pytest.raises(KeyError):
        kb.sections.read(FOREIGN, citation)
    doc["chapter_ranges"][0]["end"] = doc["content"].index("# PDF p. 2")
    replacement = client.post("/knowledge/documents", json=doc).raise_for_status().json()
    assert replacement["version"] != first["version"]
    assert client.get(path, headers=employee).status_code == 404
    change(kb, doc="guide")
    path = "/knowledge/citations/" + anchor("1.1") + "/section"
    assert client.get(path, headers=employee, params={"cursor": cursor}).status_code == 404
    change(kb, "withdraw", doc="guide")
    assert client.get(path, headers=employee).status_code == 404


@pytest.mark.parametrize("bad", ["middle", "cross", "reversed", "string", "not_heading"])
def test_invalid_span_rejects_whole_batch(api, bad):
    store, _, _, client = api
    doc = document()
    spans = doc["chapter_ranges"]
    if bad == "middle":
        spans[0]["end"] -= 1
    elif bad == "cross":
        spans[0]["end"] = spans[1]["end"]
    elif bad == "reversed":
        spans.reverse()
    elif bad == "string":
        spans[0]["start"] = str(spans[0]["start"])
    else:
        spans[0]["start"] = 0
    result = client.post("/knowledge/batch", json={"documents": [
        {"document_id":"first", "title":"First","content":"Original"}, doc]})
    assert result.status_code == 422
    with store.db() as db:
        assert db.execute("SELECT COUNT(*) FROM knowledge_documents").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_frozen_chapter_uses_only_published_tenant_ranges(knowledge, tmp_path):
    doc = document()
    for name, visibility in [("guide","tenant"),("draft","tenant"),("personal","private")]:
        knowledge.add_many(SUPPORT, [doc | {"document_id":name, "visibility":visibility}])
        if name != "draft":
            change(knowledge, doc=name)
    state = EvalState(knowledge.store, "manual-freeze")
    manifest = freeze(state, SUPPORT, EvalDataset(intent_cases=[{"message":"你好","expected":"general"}]).model_dump(),
                      Path(__file__).resolve().parents[1])
    assert len(manifest["chapter_ranges"]) == 2
    sandbox = EvalSandbox(knowledge.store, knowledge, manifest, tmp_path / "snapshot")
    try:
        await sandbox.open(SUPPORT)
        anchor = section_directory(sandbox.kb, USER, "guide","1.1")["items"][0]["citation"]
        page = sandbox.kb.sections.read(USER, anchor)
        assert page["end"] == doc["chapter_ranges"][0]["end"]
    finally:
        await sandbox.close()
