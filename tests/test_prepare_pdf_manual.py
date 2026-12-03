import json

import pytest

from resolvedesk.retrieval import markdown_chunks
from test_current_api_cli import api
from test_knowledge_governance import metadata
from tools.prepare_pdf_manual import Manual, prepare_upload, read_manual


def test_pdf_page_numbers_survive_blank_pages_literal_markup_and_ambiguous_bookmarks():
    manual = Manual("example", ["Intro", "", "Same\nSame\n# Spoof\n```\nUnique\nFact", "Appendix"],
                    {3: {"same", "unique", "absent"}})
    chunks = markdown_chunks(manual.markdown())
    assert [c["section"] for c in chunks] == ["PDF p. 1", "PDF p. 3", "PDF p. 3 / Unique", "PDF p. 4"]
    assert "Same\nSame" in chunks[1]["content"]
    assert "Fact" in chunks[2]["content"]
    assert "## " not in manual.markdown(bookmarks=False)


@pytest.mark.parametrize("encrypted", [False, True])
def test_offline_parser_reports_unreadable_manuals(tmp_path, encrypted):
    writer = pytest.importorskip("pypdf").PdfWriter()
    writer.add_blank_page(width=100, height=100)
    if encrypted:
        writer.encrypt("test")
    path = tmp_path / "manual.pdf"
    writer.write(path)
    with pytest.raises(ValueError, match="unencrypted|No text layer"):
        read_manual(path)


def test_upload_review_read_physical_page_then_withdraw(api):
    _, _, _, client = api
    manual = Manual("example", ["Intro", "", "Power\nRead the VDD threshold."], {3: {"power"}})
    payload = prepare_upload(manual, "manual", "Service manual", True)
    employee = {"Authorization": "Bearer user-api"}
    files = {"file": ("review.json", payload, "application/json")}
    assert client.post("/knowledge/upload", headers=employee, files=files).status_code == 403
    client.post("/knowledge/upload", files=files).raise_for_status()
    query = {"document_id": "manual", "query": "VDD threshold", "mode": "bm25"}

    def search():
        return client.post("/knowledge/search", headers=employee, json=query).raise_for_status().json()["items"]

    def versioned_request():
        row, = client.get("/knowledge/publications").raise_for_status().json()
        return {"version": row["version"], "revision": row["revision"], "note": "Reviewer checked PDF"}

    def review(action):
        request = dict(versioned_request(), action=action)
        client.post("/knowledge/publications/manual/review", json=request).raise_for_status()

    assert not search()
    client.put("/knowledge/publications/manual/metadata",
               json=dict(versioned_request(), metadata=metadata())).raise_for_status()
    review("publish")
    hit = search()[0]
    citation_path = "/knowledge/citations/" + hit["citation"]
    citation = client.get(citation_path, headers=employee).raise_for_status().json()
    assert citation["section"] == "PDF p. 3 / Power"
    assert citation["content"] == json.loads(payload)[0]["content"][citation["start"]:citation["end"]]
    review("withdraw")
    assert not search()
    assert client.get(citation_path, headers=employee).status_code == 404
