"""Compare named-entry navigation and scoped hybrid search on one authorized SQLite reference."""
import argparse
import json
from pathlib import Path
import re

from resolvedesk.section_directory import section_directory
from tools.compare_public_manual import ROOT, digest, local, write_new


def benchmark():
    path = ROOT / "evaluation/sqlite_result_code_lookup.json"
    fixture = json.loads(path.read_bytes())
    entries = list(fixture["catalog"].values())
    content = "\n\n".join(f"## ({e['number']}) {e['title']}\n{e['body']}" for e in entries) + "\n"
    controls = [{"id": f"{key}.{e['title']}", "query": selector, "alternatives": [[e["title"]]]}
                for e in entries for key, selector in [("name", e["title"]), ("number", f"错误码 {e['number']}")]]
    human = fixture["cases"]
    suite = {"document":"sqlite-result-codes", "title":"SQLite Result and Error Codes", "cases":controls,
             "applicability":["SQLite"],"publisher_url":fixture["source"]}
    def verify(kb, employee, entry):
        seen = {}
        def lookup(selector):
            if selector in seen:
                return seen[selector]
            matches = section_directory(kb, employee, suite["document"], selector, version=entry["version"])
            row = {"total":matches["total"], "titles":[]}
            for h in matches["items"]:
                page = kb.sections.read(employee, h["citation"])
                assert page["version"] == entry["version"] and page["heading"] == h["title"]
                for span in page["items"]:
                    assert span["content"] == content[span["start"]:span["end"]]
                row["titles"].append(h["title"])
            seen[selector] = row
            return row
        routed = {}
        for control in controls:
            lookup(control["query"])
            auto = kb.search(employee, control["query"], document_id=suite["document"])
            assert not auto["degraded"] and auto["effective_mode"] == "definition_directory"
            assert all(h["version"] == entry["version"] for h in auto["items"])
            routed[control["query"]] = [h["section"].split()[-1] for h in auto["items"]]
        # Enumerate only literal codes actually supplied by the user. Keep ambiguous
        # alternatives visible rather than selecting one using the accepted answer.
        question_rows = []
        for case in human:
            explicit = set(case["user_symbols"]) | set(re.findall(r"(?<![A-Za-z0-9_])SQLITE_[A-Z0-9_]+", case["query"]))
            explicit.update("错误码 " + n for n in re.findall(r"\(([0-9]{1,10})\)",case["query"]))
            labels = {title.split()[-1] for q in explicit for title in lookup(q)["titles"]}
            unresolved = sorted(q for q in explicit if not lookup(q)["total"])
            selected = next(iter(labels)) if len(labels) == 1 and not unresolved else None
            question_rows.append({"id":case["id"], "selectors":sorted(explicit), "resolved":sorted(labels),
                                  "unresolved":unresolved,"unique":selected,"linked_target":bool(selected and selected in case["targets"])})
        return {"directory":seen, "routed_search":routed, "user_cases":question_rows}

    run = local(suite, content, check_sections=verify)
    measurements = {}
    for case, row in zip(controls,run["rows"],strict=True):
        kind, target = case["id"].split(".",1)
        assert case["id"] == row["id"]
        found = run["readings"]["directory"][case["query"]]
        ranked = [hit["section"].split()[-1] for hit in row["hits"]]
        measurements.setdefault(kind,[]).append({"target":target,"query":case["query"],"ranked_sections":ranked,
            "hybrid_rank":ranked.index(target)+1 if target in ranked else None, "directory":found,
            "automatic_search":run["readings"]["routed_search"][case["query"]] == [target],
            "exact":found["total"]==1 and found["titles"][0].split()[-1]==target})
    summary = {k:{"n":len(v),"hybrid_first":sum(r["hybrid_rank"]==1 for r in v),
                  "hybrid_five":sum(r["hybrid_rank"] is not None for r in v),
                  "scoped_search_exact":sum(r["automatic_search"] for r in v),
                  "directory_exact":sum(r["exact"] for r in v)} for k,v in measurements.items()}
    return {"method":"Known-item lookup. All 105 externally published SQLite codes, asked once by symbol and once "
                     "by tagged number. One document in PostgreSQL and Chroma. Native hybrid asks across the single "
                     "indexed reference; compare selected-manual automatic search and direct directory navigation followed by reading. "
                     "14 independent historical questions are separate; selectors extracted without using answer labels. "
                     "A unique linked definition does not establish the cause of a fault.",
            "fixture_sha256":digest(path.read_bytes()),"script_sha256":digest(Path(__file__).read_bytes()),
            "version":run["version"],"embedding":run["embedding"],"chunks":run["chunks"],"metrics":summary,
            "rows":measurements,"independent_questions":run["readings"]["user_cases"]}


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out",type=Path)
    args=parser.parse_args()
    if args.out.exists():
        parser.error("Choose a new report path")
    result=benchmark()
    write_new(args.out,result)
    print(result["metrics"])
