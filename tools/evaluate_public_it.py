"""Offline public IT retrieval evaluation. No chat model or application database."""
import argparse
import hashlib
import json
import re
from pathlib import Path

import numpy as np

from resolvedesk.retrieval import BM25Index, LocalEmbedding, markdown_chunks, rrf
from tools.public_it_sources import ASK_FILES, ASK_REV, MANIFEST, ROOT, askubuntu, manuals


def fingerprint(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def encode(encoder, texts, query=False):
    # Bucket similar lengths together to avoid padding short chunks to a full page.
    order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
    vectors = [None] * len(order)
    for offset in range(0, len(order), 96):
        keys = order[offset:offset + 96]
        batch = encoder.embed([texts[i] for i in keys], query=query)
        for i, vector in zip(keys, batch, strict=True):
            vectors[i] = vector
    return np.asarray(vectors, dtype=np.float32)


def summarize(rows):
    positive = [row for row in rows if row["relevant"]]
    result = {}
    for mode in rows[0]["top5"]:
        hits, reciprocal, recall = 0, 0.0, 0.0
        for row in positive:
            gold = set(row["relevant"])
            ranks = [rank for rank, doc in enumerate(row["top5"][mode], 1) if doc in gold]
            if ranks:
                hits += 1
                reciprocal += 1 / ranks[0]
            recall += len(ranks) / len(gold)
        n = len(positive)
        result[mode] = dict(scored=n, hits=hits, hit_at_5=hits / n, recall_at_5=recall / n,
                            mrr_at_5=reciprocal / n)
    return result


def evaluate(encoder, passages, cases, pool_order=False):
    # Each passage owns a document. Ties use stable source order; collapse chunks only after ranking.
    owners, texts = zip(*passages)
    index = BM25Index(texts)
    vectors = encode(encoder, texts)
    queries = encode(encoder, [c["query"] for c in cases], query=True)
    output = []
    for case, query in zip(cases, queries, strict=True):
        candidates = case.get("pool", range(len(texts)))
        scores = index.matching_scores(case["query"])
        sparse = sorted((i for i in candidates if i in scores), key=lambda i: (-scores[i], i))[:40]
        cosine = vectors @ query
        dense = sorted(candidates, key=lambda i: (-cosine[i], i))[:40]
        fusion, _ = rrf([sparse, dense])
        rankings = {"bm25": sparse, "e5": dense, "rrf": fusion}
        if pool_order:
            rankings["released_candidate_order"] = candidates
        top = {mode: list(dict.fromkeys(owners[i] for i in ranking))[:5]
               for mode, ranking in rankings.items()}
        output.append(dict(id=case["id"], group=case["group"], relevant=case["relevant"], top5=top))
    return output


def render_article(raw):
    front = re.match(r"^---\s*\n(.*?)\n---\s*\n", raw, re.S)
    if not front:
        raise ValueError("Missing article front matter")
    title = re.search(r"^title:\s*(.+)$", front[1], re.M)
    if not title:
        raise ValueError("Missing title")
    body = re.sub(r"<!--.*?-->", "", raw[front.end():], flags=re.S)
    # Hugo glossaries can carry visible Chinese in their text attribute.
    body = re.sub(r'\{\{<\s*glossary_tooltip\s+text="([^"]+)"[^}]*>\}\}', r"\1", body)
    body = re.sub(r"\{\{[<%].*?[>%]\}\}", "", body, flags=re.S)
    body = re.sub(r"\n[ \t]*\n(?:[ \t]*\n)+", "\n\n", body)
    return title[1].strip().strip("\"'"), body.strip()


def chinese():
    docs = {}
    for path, raw in manuals().items():
        title, body = render_article(raw)
        if len(body) >= 150:
            docs[path] = (title, body)
    external = len(docs)
    catalog = json.loads((ROOT / "knowledge/reference/catalog.json").read_bytes())
    for item in catalog["documents"]:
        docs[item["document_id"]] = (item["title"], (ROOT / item["path"]).read_text(encoding="utf8"))
    passages = []
    for doc, (title, content) in sorted(docs.items()):
        for part in markdown_chunks(content):
            passages.append((doc, title + "\n" + part["section"] + "\n" + part["content"]))
    legacy = ROOT / "evaluation/iteration3_retrieval_holdout.json"
    ops = ROOT / "evaluation/public_it_ops_queries_v1.json"
    cases = [dict(id=c["id"], query=c["query"], group="service_desk", relevant=c["relevant_documents"])
             for c in json.loads(legacy.read_bytes())["cases"]]
    cases.extend(dict(id=c["id"], query=c["query"], group="kubernetes", relevant=[c["document"]])
                 for c in json.loads(ops.read_bytes())["cases"])
    assert all(set(c["relevant"]) <= docs.keys() for c in cases)
    assert len({c["id"] for c in cases}) == len(cases)
    return passages, cases, dict(public_articles=external, internal_manuals=len(docs) - external,
            corpus_documents=len(docs), passages=len(passages), sources_sha256=fingerprint(MANIFEST),
            legacy_cases_sha256=fingerprint(legacy), new_cases_sha256=fingerprint(ops),
            scope="Full local Markdown text except comments, Hugo markup and pages with fewer than 150 body characters. No linked snippets fetched. Full-pool chunk ranking, top-40/channel, document dedup before top-5. No-answer rows excluded from ranking metrics.")


def english():
    raw, docs, titles = askubuntu()
    ordered = sorted(docs)
    lookup = {doc: i for i, doc in enumerate(ordered)}
    cases = [dict(id=q, query=titles[q], group="askubuntu", relevant=sorted(gold),
                  pool=[lookup[c] for c in pool]) for q, gold, pool in raw]
    return [(doc, titles[doc]) for doc in ordered], cases, dict(corpus_documents=len(docs),
            revision=ASK_REV, input_sha256=ASK_FILES, scope="Official test split. Title-only, per-query published candidates, shared BM25 IDF over union of candidate titles. Excludes no-positive rows from metrics as in the source. Not full-corpus search.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", choices=("chinese", "askubuntu"))
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Choose a new report path")
    inputs = chinese if args.suite == "chinese" else english
    passages, cases, meta = inputs()
    print(f"{args.suite}: {len(passages)} passages; {len(cases)} queries", flush=True)
    model = LocalEmbedding(ROOT / "data/models/multilingual-e5-small")
    rows = evaluate(model, passages, cases, pool_order=args.suite == "askubuntu")
    metrics = {"all": summarize(rows)}
    if args.suite == "chinese":
        for group in ("service_desk", "kubernetes"):
            metrics[group] = summarize([r for r in rows if r["group"] == group])
    report = dict(suite=args.suite, model=model.identity, count=len(rows), no_positive=sum(not r["relevant"] for r in rows),
                  design=meta, metrics=metrics, source_sha256={p.name:fingerprint(p) for p in (
                  Path(__file__), ROOT / "resolvedesk/retrieval.py", ROOT / "tools/public_it_sources.py")}, rows=rows)
    with args.output.open("x", encoding="utf8") as out:
        json.dump(report, out, ensure_ascii=False, indent=2)
        out.write("\n")
    print(json.dumps(metrics, ensure_ascii=False))


if __name__ == "__main__":
    main()
