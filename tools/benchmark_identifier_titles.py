"""Replay a fixed identifier-to-heading rule and test on independently cited error codes."""
import argparse
import json
from pathlib import Path

from tools.audit_manual_rank_stages import PAIRS
from tools.compare_public_manual import ROOT, digest, local, write_new

import re

TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9_]*(?:[-.][A-Za-z0-9_]+)*")


def symbols(text):
    return {token for token in TOKEN.findall(text.replace("\\_", "_"))
            if len(token) >= 2 and token.isupper()}


def promote(query, hits):
    """Promote only when all named symbols resolve to one heading family in the winning document."""
    wanted = symbols(query)
    if not wanted or not hits:
        return 0
    first = hits[0]
    eligible = []
    for i, hit in enumerate(hits[:5]):
        if (hit.get("document_id"), hit.get("version")) != (first.get("document_id"), first.get("version")):
            continue
        path = hit["section"].split(" / ")
        for depth in range(len(path)):
            family = " / ".join(path[:depth + 1])
            if wanted <= symbols(family):
                eligible.append((i, family))
                break
    families = {family for _, family in eligible}
    return eligible[0][0] if len(families) == 1 else 0


def measure(query, hits, relevant):
    index = promote(query, hits)
    indices = [index] + [i for i in range(len(hits)) if i != index] if hits else []
    def rank(order):
        return next((r for r, i in enumerate(order, 1) if relevant[i]), None)
    return {"symbols": sorted(symbols(query)), "baseline": rank(range(len(hits))), "proposed": rank(indices),
            "promoted_from": index + 1 if index else None,
            "candidates": [{"section": h["section"], "sha256": h["content_sha256"], "relevant": flag}
                           for h, flag in zip(hits, relevant, strict=True)]}


def summary(rows):
    return {"cases": len(rows), "before": sum(r["baseline"] == 1 for r in rows),
            "after": sum(r["proposed"] == 1 for r in rows), "top5": sum(r["baseline"] is not None for r in rows),
            "promotions": sum(bool(r["promoted_from"]) for r in rows),
            "gains": [r["id"] for r in rows if r["baseline"] != 1 and r["proposed"] == 1],
            "losses": [r["id"] for r in rows if r["baseline"] == 1 and r["proposed"] != 1]}


def benchmark():
    inputs = {}
    def read(path):
        raw = (ROOT / path).read_bytes()
        inputs[path] = digest(raw)
        return json.loads(raw)

    all_rows, questions = [], {}
    for suite, local_name, peer_name in PAIRS:
        path = f"evaluation/public_manual_{suite}.json"
        cases = read(path)
        baseline = read(f"reports/{local_name}.json")
        peer = read(f"reports/{peer_name}.json")
        assert baseline["suite_sha256"] == peer["suite_sha256"] == inputs[path]
        assert baseline["manual_sha256"] == peer["source_sha256"] == cases["sha256"]
        for case, row, remote in zip(cases["cases"], baseline["local"]["rows"], peer["rows"], strict=True):
            assert case["id"] == row["id"] == remote["id"] and case["id"] not in questions
            questions[case["id"]] = case["query"]
            hits = row["hits"]
            result = measure(case["query"], hits, [h["matched_alternative"] is not None for h in hits])
            all_rows.append({"id": case["id"], "suite": suite,
                             "peer_top1": remote["hits"][0]["matched_alternative"] is not None, **result})

    pdf = read("reports/dual-layout-pm0056.json")
    for name, hashed in pdf["suite_sha256"].items():
        assert hashed == inputs[f"evaluation/{name}.json"]
    pdf_rows = []
    for row in pdf["rows"]:
        hits = row["hits"]
        pdf_rows.append({"id": row["id"], **measure(questions[row["id"]], hits,
                                                 [h["matched_alternative"] is not None for h in hits])})

    fixture = read("evaluation/sqlite_result_code_lookup.json")
    chunks = [f"## ({r['number']}) {r['title']}\n{r['body']}" for r in fixture["catalog"].values()]
    content = "\n\n".join(chunks) + "\n"
    lookups, variants = [], {}
    for case in fixture["cases"]:
        title = case["query"]
        extra = [s for s in case["user_symbols"] if s not in symbols(title)]
        longer = (title + " " + " ".join(extra)).strip()
        for query in dict.fromkeys([title, longer]):
            ident = str(len(lookups))
            lookups.append({"query":query, "id":ident, "alternatives":[[target] for target in case["targets"]]})
            variants[case["id"], query] = ident
    suite = {"document":"sqlite-result-codes", "title":"SQLite Result and Error Codes", "cases":lookups,
             "applicability":["SQLite"],"publisher_url":fixture["source"]}
    run = local(suite, content)
    by_id = {r["id"]: r["hits"] for r in run["rows"]}
    sqlite = {"title": [], "title_with_user_codes": []}
    for case in fixture["cases"]:
        title = case["query"]
        extra = [s for s in case["user_symbols"] if s not in symbols(title)]
        for key, query in [("title", title), ("title_with_user_codes", (title + " " + " ".join(extra)).strip())]:
            hits = by_id[variants[case["id"], query]]
            # A neighboring entry mentioning the symbol is insufficient: use the actual linked heading.
            flags = [h["section"].split()[-1] in case["targets"] for h in hits]
            sqlite[key].append({"id":case["id"], **measure(query, hits, flags)})
    return {"method": "No tuning. Named uppercase symbols must all match one heading family in original top five. "
                      "Stable order inside that family and unchanged candidate membership. Public Markdown = single-span facts. "
                      "PDF reuses 28 of those questions on a different parsing. SQLite = independent accepted-answer linked section, "
                      "not a judgment of answer correctness. For each title we also replay the query with symbols from the question only.",
            "inputs":inputs, "scorer_sha256":digest(Path(__file__).read_bytes()),
            "markdown":{"metrics":summary(all_rows), "peer_top1":sum(r["peer_top1"] for r in all_rows),
                        "groups":{s:summary([r for r in all_rows if r["suite"]==s]) for s,_,_ in PAIRS}, "rows":all_rows},
            "pdf":{"metrics":summary(pdf_rows), "rows":pdf_rows},
            "sqlite":{"entries":len(fixture["catalog"]), "chunks":run["chunks"], "embedding":run["embedding"],
                      "document_sha256":digest(content.encode()), "unique_queries":len(lookups),
                      **{key:{"metrics":summary(rows),"rows":rows} for key,rows in sqlite.items()}}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    if args.out.exists():
        parser.error("Choose a new report path")
    output = benchmark()
    write_new(args.out, output)
    print({key:output[key]["metrics"] for key in ("markdown","pdf")})
    print({key:output["sqlite"][key]["metrics"] for key in ("title","title_with_user_codes")})
