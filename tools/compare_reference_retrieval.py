"""Replay a supplied reference KnowledgeBase with the same local E5 and frozen queries."""
import argparse
import hashlib
import importlib.util
import json
import threading
import uuid
from pathlib import Path

import chromadb
import numpy as np
from chromadb.api.types import EmbeddingFunction

from resolvedesk.retrieval import LocalEmbedding
from resolvedesk.settings import ROOT


class MatchedEncoder(EmbeddingFunction):
    def __init__(self, encoder):
        self.encoder = encoder

    @staticmethod
    def name():
        return "matched-local-e5"

    def __call__(self, input):
        return [np.asarray(v, dtype=np.float32) for v in self.encoder.embed(input)]

    def embed_query(self, input):
        return [np.asarray(v, dtype=np.float32) for v in self.encoder.embed(input, query=True)]


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(source, out):
    if out.exists():
        raise FileExistsError(out)
    contract = ROOT / "evaluation/iteration3_knowledge_contract.json"
    current = ROOT / "reports/diagnostic-retrieval-frozen-holdout.json"
    baseline = json.loads(current.read_bytes())
    if baseline["contract_sha256"] != sha(contract):
        raise ValueError("Frozen question manifest changed")
    for path, digest in json.loads(contract.read_bytes())["sha256"].items():
        if sha(ROOT / path) != digest:
            raise ValueError("Frozen input changed: " + path)
    current_ranks = {r["id"]: r["rank"] for r in baseline["results"]}
    spec = importlib.util.spec_from_file_location("reference_knowledge", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    encoder = MatchedEncoder(LocalEmbedding(ROOT / "data/models/multilingual-e5-small"))
    client = chromadb.EphemeralClient(settings=chromadb.Settings(anonymized_telemetry=False))
    name = "ref-" + uuid.uuid4().hex
    collection = client.create_collection(name, embedding_function=encoder)
    # Run the source methods unmodified. Supply an isolated collection and avoid default seeding.
    kb = module.KnowledgeBase.__new__(module.KnowledgeBase)
    kb._collection = collection
    kb._write_lock = threading.RLock()
    docs = json.loads((ROOT / "knowledge/reference/catalog.json").read_bytes())["documents"]
    rows = []
    try:
        kb.add_documents([{"document_id": d["document_id"], "title": d["title"],
                           "content": (ROOT / d["path"]).read_text(encoding="utf8")} for d in docs])
        ids = {d["title"]: d["document_id"] for d in docs}
        assert len(ids) == len(docs)
        for case in json.loads((ROOT / "evaluation/iteration3_retrieval_holdout.json").read_bytes())["cases"]:
            ranked = list(dict.fromkeys(ids[item["title"]] for item in kb.search(case["query"], top_k=5)))
            rank = next((i for i, doc in enumerate(ranked, 1) if doc in case["relevant_documents"]), None)
            rows.append({"id": case["id"], "positive": bool(case["relevant_documents"]),
                         "reference_rank": rank, "current_rank": current_ranks[case["id"]], "reference_top5": ranked})
    finally:
        client.delete_collection(name)
    positive = [r for r in rows if r["positive"]]
    def metrics(key):
        return {"recall_at_5":sum(bool(r[key]) for r in positive)/len(positive),
                "mrr_at_5":sum(1/r[key] for r in positive if r[key])/len(positive)}
    result = {"design":"Document ranking only. Reference add_documents/search methods with the same local E5; "
              "reference default encoder, model rewrites, generation and timed performance are outside this comparison.",
              "reference_source_sha256":sha(source),"contract_sha256":sha(contract),"current_report_sha256":sha(current),
              "documents_sha256":{d["document_id"]:sha(ROOT/d["path"]) for d in docs},
              "embedding":encoder.encoder.identity,"documents":len(docs),"positive":len(positive),
              "reference":metrics("reference_rank"),"resolvedesk":metrics("current_rank"),"rows":rows}
    with out.open("x", encoding="utf8") as file:
        json.dump(result, file, ensure_ascii=False, indent=2)
        file.write("\n")
    print(result["reference"], result["resolvedesk"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    run(args.source, args.out)
