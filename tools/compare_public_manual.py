"""Measure single-chunk answer evidence on a shared, content-addressed public manual."""
import argparse
from contextlib import nullcontext
import hashlib
import json
import re
import unicodedata
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import httpx

from resolvedesk.retrieval import HybridKnowledge, LocalEmbedding
from resolvedesk.schema_tables import APPLICATION_TABLES
from resolvedesk.settings import ROOT, ServiceSettings
from resolvedesk.store import Principal, Store
from resolvedesk.vectors import ChromaVectors


SUITE = ROOT / "evaluation/public_manual_pm0056.json"
PUBLIC = "http://47.122.110.137:8301"


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def normalize(text):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text).casefold().replace("\\_", "_")
                  .replace("\u00ad", "").replace("‑", "-").replace("–", "-")).strip()


def match(case, text):
    source = normalize(text)
    return next((i for i, group in enumerate(case["alternatives"])
                 if all(normalize(fragment) in source for fragment in group)), None)


def observation(case, text, **identity):
    return dict(**identity, content_sha256=digest(text.encode()), matched_alternative=match(case, text))


def summarize(rows):
    ranks = [next((i for i, h in enumerate(row["hits"], 1) if h["matched_alternative"] is not None), 0)
             for row in rows]
    return {"first_evidence_ranks": ranks, "hit_at_1": ranks.count(1), "hit_at_5": sum(bool(r) for r in ranks),
            "mrr_at_5": sum(1/r for r in ranks if r)/len(ranks), "questions": len(ranks)}


def capture(http, suite, suite_sha256):
    rows = []
    for case in suite["cases"]:
        request = {"query":case["query"],"top_k":5,"detail":"full",
                   "scope":{"docs":[suite["document"]],"targets":[],"doc_types":[]}}
        data = http.post(PUBLIC+"/api/v2/search", json=request).raise_for_status().json()
        if data["generation"] != suite["peer_generation"] or data.get("degraded"):
            raise ValueError("Public index generation changed or service degraded")
        hits = []
        for rank, item in enumerate(data["hits"], 1):
            if item["rank"] != rank or item["doc"]["doc_id"] != suite["document"]:
                raise ValueError("Unexpected document or ordering")
            c = item["chunk"]
            hits.append(observation(case,c["text"],id=c["id"],page=c.get("page"),section=c.get("heading_path"),
                                    kind=c["kind"],reasons=item.get("reasons",[])))
        rows.append({"id":case["id"],"hits":hits})
    return {"suite_sha256":suite_sha256,"captured_at":datetime.now(timezone.utc).isoformat(),
            "generation":suite["peer_generation"],"source_sha256":suite["sha256"],"rows":rows,"metrics":summarize(rows)}


def local(suite, content, *, chapter_ranges=None, check_sections=None):
    config = ServiceSettings.load(ROOT)
    encoder = LocalEmbedding(ROOT/"data/models/multilingual-e5-small")
    nonce = uuid.uuid4().hex
    schema, collection = "manual_"+nonce, "manual-"+nonce
    staff, employee = Principal("benchmark","reviewer","support"), Principal("benchmark","reader","employee")
    store = Store(config.database_url,schema=schema)
    vectors = None
    try:
        vectors = ChromaVectors(config.chroma_url,encoder.identity,collection=collection)
        kb = HybridKnowledge(store,encoder,vectors)
        entry = kb.add(staff,suite["document"],suite["title"],content,
                       chapter_ranges=chapter_ranges, metadata={"material_type":"technical_reference","applicability":suite["applicability"],
                                 "source_urls":[suite["publisher_url"]],
                                 "domains":["device_service"],"source_checked_on":"2026-11-27",
                                 "effective_from":1,"expires_at":4102444700})
        kb.publication_action(staff,suite["document"],"publish",entry["version"],1,"Isolated public manual benchmark")
        if vectors.count()!=entry["chunks"]:
            raise ValueError("Incomplete vector projection")
        rows = []
        for case in suite["cases"]:
            result = kb.search(employee,case["query"],top_k=5,mode="hybrid")
            if result["degraded"]:
                raise ValueError("Local search unexpectedly degraded")
            hits = []
            for item in result["items"]:
                if item["content"] != content[item["start"]:item["end"]]:
                    raise ValueError("Local span does not match original")
                hits.append(observation(case,item["content"],id=item["citation"],section=item["section"],
                                        start=item["start"],end=item["end"]))
            if not hits:
                rows.append({"id":case["id"], "hits":[], "first_hit_section":None})
                continue
            page = kb.sections.read(employee,hits[0]["id"])
            section_hits = [observation(case,x["content"],id=x["citation"],start=x["start"],end=x["end"])
                            for x in page["items"]]
            rows.append({"id":case["id"],"hits":hits,"first_hit_section":{"heading":page["heading"],
                         "has_more":page["next_cursor"] is not None,"hits":section_hits}})
        readings = check_sections(kb, employee, entry) if check_sections else None
        return {"version":entry["version"], "readings":readings, "chunks":entry["chunks"],"embedding":encoder.identity,"rows":rows,"metrics":summarize(rows)}
    finally:
        try:
            if vectors is not None:
                current = vectors.request("GET",vectors.base+"/"+collection)
                if vectors.name!=collection or current["id"] != vectors.path.rsplit("/",1)[-1]:
                    raise RuntimeError("Unexpected vector collection")
                vectors.request("DELETE",vectors.base+"/"+collection)
            if store.database.schema != schema:
                raise RuntimeError("Unexpected database schema")
            with store.db(True) as db:
                tables = {r[0] for r in db.execute("SELECT tablename FROM pg_tables WHERE schemaname=?", (schema,))}
                if not tables or not tables<=APPLICATION_TABLES:
                    raise RuntimeError("Unexpected schema contents")
                for t in sorted(tables):
                    db.execute(f'DROP TABLE "{schema}"."{t}"')
                db.execute(f'DROP SCHEMA "{schema}"')
        finally:
            if vectors is not None:
                vectors.close()
            store.close()


def write_new(path, data):
    with path.open("x",encoding="utf-8") as out:
        json.dump(data,out,ensure_ascii=False,indent=2)
        out.write("\n")


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", type=Path, default=SUITE)
    parser.add_argument("--flat-label-ablation", action="store_true",
                        help="Keep the export's original repeated headings when indexing the isolated manual.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--capture-peer",type=Path,help="One normal public query per case, sequentially")
    group.add_argument("--reuse-peer",type=Path,help="Reuse a frozen peer response summary")
    parser.add_argument("--out",type=Path,required=True)
    args = parser.parse_args()
    if args.out.exists() or (args.capture_peer and args.capture_peer.exists()):
        raise FileExistsError("Choose a new output path")
    suite_bytes = args.suite.read_bytes()
    suite = json.loads(suite_bytes)
    # Keep the original byte-frozen PM0056 suites reproducible.
    if suite["document"] == "PM0056":
        suite.setdefault("title", "意法半导体 PM0056_CortexM3_F1-F2 编程手册")
        suite.setdefault("applicability", ["STM32 Cortex-M3"])
        suite.setdefault("publisher_url", "https://www.st.com/resource/en/programming_manual/pm0056.pdf")
    with httpx.Client(timeout=30) as http:
        raw = http.get(suite["source"]).raise_for_status().content
        if digest(raw)!=suite["sha256"]:
            raise ValueError("Upstream manual changed")
        content = raw.decode("utf-8")
        if any(match(c,content) is None for c in suite["cases"]):
            raise ValueError("A prescribed fact is absent from the source manual")
        if args.capture_peer:
            peer = capture(http,suite,digest(suite_bytes))
            write_new(args.capture_peer,peer)
        else:
            peer = json.loads(args.reuse_peer.read_bytes())
    if peer["suite_sha256"]!=digest(suite_bytes) or peer["source_sha256"]!=suite["sha256"]:
        raise ValueError("Capture belongs to different input")
    label_policy = (patch("resolvedesk.retrieval.qualify_flat_sections", side_effect=lambda chunks: chunks)
                    if args.flat_label_ablation else nullcontext())
    with label_policy:
        ours = local(suite,content)
    report = {"suite_sha256":peer["suite_sha256"],"manual_sha256":suite["sha256"],
              "capture_sha256":digest((args.capture_peer or args.reuse_peer).read_bytes()),
              "peer":peer["metrics"],"local":ours,"retrieval_sha256":digest((ROOT/"resolvedesk/retrieval.py").read_bytes()),
              "section_reader_sha256":digest((ROOT/"resolvedesk/manual_sections.py").read_bytes()),
              "flat_label_ablation":args.flat_label_ablation,
              "scope":"Top 5 single-hit fact evidence. Public deployed search versus local native hybrid with published SQL scope and Chroma; no generation, no local LLM rewrite/rerank, no time comparison."}
    write_new(args.out,report)
    print({"peer":peer["metrics"],"local":ours["metrics"],"local_chunks":ours["chunks"]})
