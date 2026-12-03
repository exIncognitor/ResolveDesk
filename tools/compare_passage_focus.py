"""Replay the same authorized top-five chunks and use the same E5 to score smaller evidence units."""
import argparse
import json
from pathlib import Path
import re
import time

import httpx
import numpy as np

from resolvedesk.retrieval import LocalEmbedding
from tools.compare_public_manual import ROOT, digest, match, summarize, write_new


def focus_units(heading, content):
    """Score a paragraph/list item or individual table row while keeping its citation on the parent."""
    units = []
    for line in content.splitlines():
        line = line.strip()
        if not line or line.startswith(("#", "<!--")) or not any(c.isalpha() for c in line):
            continue
        sentences = re.split(r"(?<=[。！？])|(?<=[.!?])\s+(?=[A-Z])", line)
        units.extend(part for part in sentences if part and any(c.isalnum() for c in part))
    return [heading + "\n" + text for text in (units or [content])]


def rerank(model, cache, query, hits, source):
    groups = [focus_units(h["section"], source[h["start"]:h["end"]]) for h in hits]
    missing = list(dict.fromkeys(u for group in groups for u in group if u not in cache))
    if missing:
        cache.update(zip(missing, model.embed(missing), strict=True))
    q, = model.embed([query], query=True)
    scores = [max(float(np.dot(q, cache[u])) for u in group) for group in groups]
    new = sorted(range(len(hits)), key=lambda i: -scores[i])
    positions = {index:rank for rank,index in enumerate(new)}
    # Fixed before scoring: favor local evidence 3:2 over the first-stage rank.
    order = sorted(range(len(hits)), key=lambda i: 3*positions[i] + 2*i)
    return order, scores


def run(suite_path, capture_path):
    suite, capture = [json.loads(p.read_bytes()) for p in (suite_path, capture_path)]
    source_bytes = httpx.get(suite["source"], timeout=45).raise_for_status().content
    if (digest(source_bytes) != suite["sha256"] or suite["sha256"] != capture["manual_sha256"]
            or digest(suite_path.read_bytes()) != capture["suite_sha256"]):
        raise ValueError("Source or query set differs from the recorded ranking")
    source = source_bytes.decode()
    model = LocalEmbedding(ROOT/"data/models/multilingual-e5-small")
    if model.identity != capture["local"]["embedding"]:
        raise ValueError("Wrong E5 revision")
    cache, rows = {}, []
    started = time.monotonic()
    for case, row in zip(suite["cases"], capture["local"]["rows"], strict=True):
        if row["id"] != case["id"]:
            raise ValueError("Case mismatch")
        hits = row["hits"]
        for hit in hits:
            excerpt = source[hit["start"]:hit["end"]]
            if digest(excerpt.encode()) != hit["content_sha256"] or match(case, excerpt) != hit["matched_alternative"]:
                raise ValueError("Recorded evidence differs from source")
        order, scores = rerank(model, cache, case["query"], hits, source)
        rows.append({"id":row["id"], "original_positions":[i+1 for i in order], "scores_in_original_order":scores,
                     "hits":[hits[i] for i in order]})
    return {"scope":"Rerank only the identical recorded top-five; original spans and grading. Same encoder, max query-to-unit cosine, fixed 3:2 rank blend. No paid calls or new candidate retrieval.",
            "suite_sha256":digest(suite_path.read_bytes()), "manual_sha256":suite["sha256"],
            "capture_sha256":digest(capture_path.read_bytes()), "scorer_sha256":digest(Path(__file__).read_bytes()),
            "encoder":model.identity, "unique_passages_encoded":len(cache), "elapsed_s":round(time.monotonic()-started,3),
            "baseline":summarize(capture["local"]["rows"]), "candidate":summarize(rows),
            "peer":capture["peer"], "rows":rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("suite", "capture", "out"):
        parser.add_argument("--"+name, type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists():
        raise FileExistsError("Choose a new output path")
    report = run(args.suite, args.capture)
    write_new(args.out, report)
    print({k:report[k] for k in ("baseline","candidate","peer","unique_passages_encoded","elapsed_s")})
