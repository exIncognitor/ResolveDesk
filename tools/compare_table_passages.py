"""Paired exact-search experiment for adding column labels to table passages before indexing."""
import argparse
from bisect import bisect_right
import json
import re

import httpx
import numpy as np

from resolvedesk.retrieval import BM25Index, LocalEmbedding, markdown_chunks, rrf
from tools.compare_public_manual import ROOT, digest, match, summarize, write_new
from pathlib import Path


def linearized_bodies(source, chunks):
    """Only rewrite source-complete GFM rows; keep ordinary text and citation boundaries intact."""
    starts = [c["start"] for c in chunks]
    edits = [[] for _ in chunks]
    previous = headers = []
    fence = ""
    offset = 0
    for raw_line in source.splitlines(keepends=True):
        line = raw_line.strip()
        start = offset
        offset += len(raw_line)
        if line.startswith(("```", "~~~")):
            marker = line[:3]
            if not fence or marker == fence:
                fence = "" if fence else marker
        if fence or not (line.startswith("|") and line.endswith("|")) or "\\|" in line:
            previous = headers = []
            continue
        values = [c.strip() for c in line[1:-1].split("|")]
        if 1 < len(values) == len(previous) and all(re.fullmatch(r":?-+:?", c) for c in values):
            headers = previous
        elif headers and len(values) == len(headers) and values[0]:
            i = bisect_right(starts, start) - 1
            if i >= 0 and offset <= chunks[i]["end"]:
                pairs = [f"{label}: {value}" for label, value in zip(headers, values) if label and value]
                edits[i].append((start, offset, "; ".join(pairs) + "\n"))
        else:
            headers = []
        previous = values
    result = []
    for chunk, replacements in zip(chunks, edits, strict=True):
        fields = []
        pos = chunk["start"]
        for start, end, text in replacements:
            fields.extend((source[pos:start], text))
            pos = end
        fields.append(source[pos:chunk["end"]])
        result.append("".join(fields))
    return result, sum(map(len, edits))


def evaluate(chunks, passages, vectors, suite, query_vectors):
    lexical = BM25Index(passages)
    rows = []
    for case, query in zip(suite["cases"], query_vectors, strict=True):
        scores = lexical.matching_scores(case["query"])
        words = sorted(scores, key=lambda i: (-scores[i], i))[:40]
        nearest = np.argsort(-(vectors @ query), kind="stable")[:40].tolist()
        order, _ = rrf([words, nearest])
        hits = [{"start": chunks[i]["start"], "end": chunks[i]["end"],
                 "matched_alternative": match(case, chunks[i]["content"])} for i in order[:5]]
        rows.append({"id": case["id"], "hits": hits})
    return {"metrics": summarize(rows), "rows": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists():
        raise FileExistsError("Choose a new output path")
    suite = json.loads(args.suite.read_bytes())
    raw = httpx.get(suite["source"], timeout=30).raise_for_status().content
    if digest(raw) != suite["sha256"]:
        raise ValueError("Source changed")
    source = raw.decode()
    chunks = markdown_chunks(source)
    bodies, nrows = linearized_bodies(source, chunks)
    original = [f"{suite['title']}\n{c['section']}\n{c['content']}" for c in chunks]
    candidate = [f"{suite['title']}\n{c['section']}\n{b}" for c, b in zip(chunks, bodies, strict=True)]
    changed = [i for i in range(len(chunks)) if original[i] != candidate[i]]
    model = LocalEmbedding(ROOT / "data/models/multilingual-e5-small")
    queries = np.array(model.embed([c["query"] for c in suite["cases"]], query=True))
    vectors = np.array(model.embed(original))
    before = evaluate(chunks, original, vectors, suite, queries)
    if changed:
        vectors[changed] = model.embed([candidate[i] for i in changed])
    after = evaluate(chunks, candidate, vectors, suite, queries)
    write_new(args.out, {"suite_sha256": digest(args.suite.read_bytes()), "source_sha256": digest(raw),
                         "experiment_sha256": digest(Path(__file__).read_bytes()), "embedding": model.identity,
                         "chunks": len(chunks), "changed_chunks": len(changed), "whole_rows_linearized": nrows,
                         "method": "Exact cosine and BM25 on identical chunk boundaries, reciprocal-rank fusion, original offsets for scoring. Only index representation varies. No service latency or generation comparison.",
                         "original": before, "candidate": after})
    print(before["metrics"], after["metrics"])
