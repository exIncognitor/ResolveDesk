"""Measure natural queries and given chapter numbers on one published PDF version."""
import argparse
import json
from pathlib import Path

from tools.benchmark_pdf_pages import PDF_SHA, SUITES, body
from tools.check_numbered_sections import read_numbers
from tools.compare_public_manual import ROOT, digest, local, match, summarize, write_new
from tools.prepare_pdf_manual import read_manual


def benchmark(path):
    manual = read_manual(path)
    if manual.sha256 != PDF_SHA:
        raise ValueError("Expected the fixed PM0056 Rev 6 PDF")
    baseline = json.loads((ROOT / "reports/pm0056-pdf-pages.json").read_bytes())
    content, ranges = manual.page_layout()
    cases = {}
    for name in SUITES:
        raw = (ROOT / "evaluation" / (name + ".json")).read_bytes()
        assert digest(raw) == baseline["suite_sha256"][name]
        cases.update({c["id"]: c for c in json.loads(raw)["cases"]})
    assert len(cases) == 28 and digest(content.encode()) == baseline["page_bookmarks"]["content_sha256"]
    suite = {"document": "PM0056", "title": "PM0056 Cortex-M3 programming manual",
             "cases": list(cases.values()), "applicability": ["STM32 Cortex-M3"],
             "publisher_url": "https://www.st.com/resource/en/programming_manual/cd00228163.pdf"}
    def readings(kb, principal, entry):
        return read_numbers(kb, principal, suite["document"], entry["version"], content, cases)
    run = local(suite, content, chapter_ranges=ranges, check_sections=readings)
    assert run["embedding"] == baseline["page_bookmarks"]["embedding"]
    assert run["chunks"] == baseline["page_bookmarks"]["chunks"]
    for row in run["rows"]:
        for hit in row["hits"]:
            raw = content[hit["start"]:hit["end"]]
            assert digest(raw.encode()) == hit["content_sha256"]
            hit["matched_alternative"] = match(cases[row["id"]], body(raw))
    return {"method": "One published version in isolated PostgreSQL and Chroma, one local E5 index. "
                      "28 natural questions scored on single original chunks, 7 supplied chapter numbers on full paged evidence.",
            "pdf_sha256": manual.sha256, "content_sha256": digest(content.encode()),
            "suite_sha256": baseline["suite_sha256"], "ranges": len(ranges), "chunks": run["chunks"],
            "embedding": run["embedding"], "version": run["version"], "metrics": summarize(run["rows"]),
            "readings": run["readings"], "rows": [{"id": r["id"], "hits": r["hits"]} for r in run["rows"]]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    if args.out.exists():
        parser.error("Choose a new report path")
    report = benchmark(args.pdf)
    write_new(args.out, report)
    print(report["metrics"], "complete chapters:", report["readings"]["complete"])
