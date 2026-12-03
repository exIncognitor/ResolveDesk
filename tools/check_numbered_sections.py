"""Open seven *given* PM0056 section numbers through the authorized directory and reader."""
import argparse
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from resolvedesk.retrieval import HybridKnowledge
from resolvedesk.section_directory import section_directory
from resolvedesk.store import Principal, Store
from tools.benchmark_pdf_pages import PDF_SHA, SUITES
from tools.compare_public_manual import ROOT, digest, local, match, summarize, write_new
from tools.prepare_pdf_manual import read_manual


REQUESTS = {"3.4.8": "exclusive_result", "3.5.4": "clz_zero", "3.6.3": "sdiv_round",
            "3.8.6": "cbz_reach", "3.8.8": "byte_branch_offset", "3.9.4": "dsb_completion",
            "3.9.11": "wfe_pending"}


def observe(kb, content, cases):
    staff, employee = Principal("audit", "reviewer", "support"), Principal("audit", "reader", "employee")
    item = kb.add(staff, "pm0056", "PM0056 Rev 6", content, metadata={
        "material_type": "technical_reference", "source_urls": ["https://www.st.com/resource/en/programming_manual/cd00228163.pdf"],
        "applicability": ["STM32 Cortex-M3"], "domains": ["device_service"], "source_checked_on": "2026-11-27",
        "effective_from": 1, "expires_at": 4102444700})
    row, = kb.publications(staff)
    kb.publication_action(staff, "pm0056", "publish", item["version"], row["revision"], "Manual check")
    return read_numbers(kb, employee, "pm0056", item["version"], content, cases)


def read_numbers(kb, employee, document, version, content, cases):
    observations = []
    for number, case_id in REQUESTS.items():
        directory = section_directory(kb, employee, document, number)
        fact = {"number": number, "id": case_id, "matches": directory["total"], "complete_evidence": False}
        observations.append(fact)
        if directory["total"] != 1:
            continue
        anchor = directory["items"][0]["citation"]
        page = kb.sections.read(employee, anchor)
        spans, pages_read, seen = [], 0, set()
        while True:
            pages_read += 1
            for part in page["items"]:
                assert part["content"] == content[part["start"]:part["end"]]
                assert part["citation"] not in seen and part["version"] == version
                seen.add(part["citation"])
                spans.append(part)
            if not page["next_cursor"]:
                break
            page = kb.sections.read(employee, anchor, page["next_cursor"])
        original = "\n".join(re.sub(r"(?m)^#{1,6} PDF p\. \d+\s*$", "", s["content"]) for s in spans)
        fact.update(heading=page["heading"], section_pages_read=pages_read, chunks=len(spans),
                    physical_pages=sorted({int(n) for s in spans for n in re.findall(r"PDF p\. (\d+)", s["section"])}),
                    version=version, start=spans[0]["start"], end=spans[-1]["end"],
                    text_sha256=digest(original.encode()), complete_evidence=match(cases[case_id], original) is not None)
    return {"rows": observations, "complete": sum(r["complete_evidence"] for r in observations)}


def rank_chapters(manual, cases, suite_hashes):
    capture = json.loads((ROOT / "reports/pm0056-pdf-pages.json").read_bytes())
    assert capture["pdf_sha256"] == manual.sha256 and capture["suite_sha256"] == suite_hashes
    assert capture["page_bookmarks"]["content_sha256"] == digest(manual.markdown().encode())
    content = manual.numbered_chapters()
    suite = {"cases": list(cases.values()), "document": "PM0056", "title": "PM0056 Cortex-M3 programming manual",
             "applicability": ["STM32 Cortex-M3"],
             "publisher_url": "https://www.st.com/resource/en/programming_manual/cd00228163.pdf"}
    run = local(suite, content)
    assert run["embedding"] == capture["page_bookmarks"]["embedding"]
    for row in run["rows"]:
        for hit in row["hits"]:
            span = content[hit["start"]:hit["end"]]
            assert digest(span.encode()) == hit["content_sha256"]
            raw = re.sub(r"(?m)^#{1,6} PDF p\. \d+\s*$", "", span)
            hit["matched_alternative"] = match(cases[row["id"]], raw)
    return {"method": "Natural queries without section numbers supplied. Same PDF, encoder and SQL/Chroma "
                      "hybrid search as the frozen page-bookmark run. Each hit must contain the literal fact set.",
            "pdf_sha256": manual.sha256, "suite_sha256": suite_hashes, "encoder": run["embedding"],
            "page_bookmarks": capture["page_bookmarks"]["metrics"], "numbered_chapters": summarize(run["rows"]),
            "rows": [{"id": r["id"], "hits": r["hits"]} for r in run["rows"]], "chunks": run["chunks"]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pdf", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--ranking-only", action="store_true", help="Run the separate unassisted hybrid ranking experiment")
    args = parser.parse_args()
    if args.out.exists():
        parser.error("Choose a new report path")
    manual = read_manual(args.pdf)
    assert manual.sha256 == PDF_SHA
    cases, suite_hashes = {}, {}
    for suite in SUITES:
        raw = (ROOT / "evaluation" / (suite + ".json")).read_bytes()
        suite_hashes[suite] = digest(raw)
        cases.update({r["id"]: r for r in json.loads(raw)["cases"]})
    if args.ranking_only:
        report = rank_chapters(manual, cases, suite_hashes)
        write_new(args.out, report)
        print(report["numbered_chapters"])
        raise SystemExit(0)
    report = {"pdf_sha256": PDF_SHA, "suite_sha256": suite_hashes,
              "method": "Seven explicit section numbers, with the existing literal fact groups. "
                        "Combine all pages actually returned by the section reader. No search, model, or inference of section numbers."}
    with TemporaryDirectory(prefix="rd-numbered-sections-") as temp:
        for key, content in [("page_bookmarks", manual.markdown()), ("numbered_chapters", manual.numbered_chapters())]:
            store = Store(Path(temp) / (key + ".sqlite3"))
            try:
                report[key] = observe(HybridKnowledge(store), content, cases)
            finally:
                store.close()
    write_new(args.out, report)
    print({key: report[key]["complete"] for key in ("page_bookmarks", "numbered_chapters")})
