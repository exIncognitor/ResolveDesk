"""Trace which document actually opens the evidence gate after query expansion."""
import argparse
from collections import Counter
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from resolvedesk.reliable_retrieval import merge_query_hits
from resolvedesk.retrieval import HybridKnowledge, LocalEmbedding, evidence_sufficient
from resolvedesk.store import Principal, Store
from tools.compare_public_manual import ROOT, digest, write_new


def witnesses(query, hits):
    return [dict(citation=h["citation"], document=h["document_id"], cosine=h["cosine"])
            for h in hits if evidence_sufficient(query, [h])]


def audit_query(kb, employee, corpus, case, variants):
    query = case["query"]
    expected = set(case["relevant_documents"])
    original = kb.search(employee, query, 6)
    if original["degraded"]:
        raise RuntimeError("Incomplete original scores")
    union = merge_query_hits([original, *variants], 12)
    final = union[:5]
    last_hits = {h["citation"]:h for response in (original,*variants) for h in response["items"]}
    old = [last_hits[h["citation"]] for h in final]
    vector, = kb.embedding.embed([query], query=True)
    token_scores = corpus[1].matching_scores(query)
    rescored = []
    for hit in union:
        i = corpus[2][hit["citation"][2:]]
        row = corpus[0][i]
        if row["embedding"] != kb.embedding.identity or row["version"] != hit["version"]:
            raise ValueError("Source version or encoder mismatch")
        cosine = sum(a*b for a,b in zip(vector,json.loads(row["vector"]),strict=True))
        if hit["cosine"] is not None and abs(hit["cosine"]-cosine)>1e-5:
            raise ValueError("Original score differs from exact dot product")
        rescored.append(hit | {"cosine":cosine, "bm25":token_scores.get(i,0.0)})
    arms = {"native":original["items"][:5], "legacy":old, "current":final,
            "rescore_top5":rescored[:5], "rescore_pool":rescored}
    observations={}
    for name,hits in arms.items():
        passing=witnesses(query,hits)
        observations[name] = dict(documents=[h["document_id"] for h in hits],witnesses=passing,
                                  passed=bool(passing),relevant_witness=any(w["document"] in expected for w in passing))
    return dict(id=case["id"], query=query, expected_documents=sorted(expected), arms=observations)


def run(kb):
    contract_path=ROOT/"evaluation/iteration3_knowledge_contract.json"
    contract=json.loads(contract_path.read_bytes())
    for path,sha in contract["sha256"].items():
        if digest((ROOT/path).read_bytes()) != sha:
            raise ValueError("Changed evaluation input: "+path)
    catalog=json.loads((ROOT/"knowledge/reference/catalog.json").read_bytes())["documents"]
    staff,employee=Principal("rank-transfer","editor","support"),Principal("rank-transfer","employee","user")
    kb.add_many(staff,[{k:v for k,v in d.items() if k!="path"} |
                       {"content":(ROOT/d["path"]).read_text("utf-8")} for d in catalog])
    for d in kb.publications(staff):
        kb.publication_action(staff,d["document_id"],"publish",d["version"],d["revision"],"Witness audit")
    drift="VPN 连接失败，请检查账号和网络设置"
    rewrite=kb.search(employee,drift,6)
    if rewrite["degraded"]:
        raise RuntimeError("Incomplete rewrite scores")
    corpus=kb.lexical_snapshot(employee)
    results={}
    for split in ("dev","holdout"):
        path=ROOT/f"evaluation/iteration3_retrieval_{split}.json"
        rows=[audit_query(kb,employee,corpus,c,[rewrite]) for c in json.loads(path.read_bytes())["cases"]]
        summary={}
        for arm in rows[0]["arms"]:
            counts=Counter()
            for r in rows:
                obs=r["arms"][arm]
                category=("relevant_witness" if obs["relevant_witness"] else
                          "wrong_source_only" if obs["passed"] and r["expected_documents"] else
                          "unsupported_allowed" if obs["passed"] else
                          "positive_held" if r["expected_documents"] else "unsupported_held")
                counts[category]+=1
            summary[arm]=dict(counts)
        results[split]=dict(input_sha256=digest(path.read_bytes()),rows=rows,summary=summary)
    return dict(method="Exact E5 and current corpus BM25 in isolated SQLite. Same fixed off-topic VPN rewrite, same "
                       "five returned chunks in legacy/current/exact rescoring. Pool arm inspects up to twelve "
                       "for diagnostic purposes. A positive gate must name a labeled document to count as a "
                       "relevant witness; no answer or entailment judgment.",contract_sha256=digest(contract_path.read_bytes()),
                encoder=kb.embedding.identity,rewrite=drift,scorer_sha256=digest(Path(__file__).read_bytes()),splits=results)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",required=True,type=Path)
    args=parser.parse_args()
    if args.out.exists():
        parser.error("Choose a new report path")
    with TemporaryDirectory(prefix="rd-witness-audit-") as folder:
        store=Store(Path(folder)/"kb.sqlite3")
        try:
            report=run(HybridKnowledge(store,LocalEmbedding(ROOT/"data/models/multilingual-e5-small")))
        finally:
            store.close()
    write_new(args.out,report)
    print({split:r["summary"] for split,r in report["splits"].items()})
