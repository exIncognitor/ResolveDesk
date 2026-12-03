"""Paired native hybrid retrieval on the same text-layer PDF and fixed question sets."""
import argparse
import json
from pathlib import Path
import re

import pypdf

from resolvedesk.retrieval import markdown_chunks
from resolvedesk.settings import ROOT
from tools.compare_public_manual import digest, local, match, summarize, write_new
from tools.prepare_pdf_manual import read_manual


PDF_SHA = "773eaa32930fcd54fb987316cb8edc2f0716c7957f36bb62e721b0fa0be29671"
MIRROR = ("https://raw.githubusercontent.com/s2nmt/STM32_Bare-metal_Tool_Series/"
          "a665cfd3775eca8b53104fc5dfd5ea67b4935d94/00_Docs/PM0056_cortexM3_programming_manual.pdf")
SUITES = ["public_manual_pm0056", "public_manual_pm0056_transfer", "public_manual_pm0056_section_holdout"]


def body(span):
    # Page numbers injected by the converter must not satisfy numeric gold facts.
    return re.sub(r"(?m)^# PDF p\. \d+\n", "", span).replace("\n## ", "\n").removeprefix("## ")


def benchmark(pdf):
    manual = read_manual(pdf)
    if manual.sha256 != PDF_SHA:
        raise ValueError("Expected the fixed PM0056 Rev 6 PDF")
    cases = []
    inputs = {}
    for name in SUITES:
        raw = (ROOT / "evaluation" / (name + ".json")).read_bytes()
        inputs[name] = digest(raw)
        cases.extend(json.loads(raw)["cases"])
    assert len({case["id"] for case in cases}) == len(cases) == 28
    result = {"source": MIRROR, "pdf_sha256": PDF_SHA, "physical_pages": len(manual.pages),
              "pypdf_version": pypdf.__version__, "suite_sha256": inputs,
              "scope": "Within-PDF comparison. The peer used a different parsed document. "
                       "Page oracle and single-span hits are scored separately."}
    suite = {"cases": cases, "document": "PM0056", "title": "PM0056 Cortex-M3 programming manual",
             "applicability": ["STM32 Cortex-M3"], "publisher_url": "https://www.st.com/resource/en/programming_manual/cd00228163.pdf"}
    page_oracle = {c["id"]: [i for i, page in enumerate(manual.pages, 1) if match(c, page) is not None]
                   for c in cases}
    result["pages_with_literal_evidence"] = page_oracle
    for variant, with_bookmarks in [("page_only", False), ("page_bookmarks", True)]:
        content = manual.markdown(with_bookmarks)
        spans = markdown_chunks(content)
        run = local(suite, content)
        rows = []
        for case, row in zip(cases, run["rows"], strict=True):
            assert case["id"] == row["id"]
            hits = []
            for hit in row["hits"]:
                text = content[hit["start"]:hit["end"]]
                page = int(re.match(r"^PDF p\. (\d+)(?: / |$)", hit["section"])[1])
                hits.append({"section": hit["section"], "physical_page": page,
                             "start": hit["start"], "end": hit["end"], "sha256": digest(text.encode()),
                             "matched_alternative": match(case, body(text))})
            rows.append({"id": case["id"], "hits": hits,
                         "any_chunk_contains_gold": any(match(case, body(s["content"])) is not None for s in spans)})
        result[variant] = {"metrics": summarize(rows), "chunks": len(spans), "embedding": run["embedding"],
                           "content_sha256": digest(content.encode()), "rows": rows}
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    if args.out.exists():
        parser.error("Choose a new report path")
    report = benchmark(args.pdf)
    write_new(args.out, report)
    print({k: report[k]["metrics"] for k in ("page_only", "page_bookmarks")})
