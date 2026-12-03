"""Check the manual-heading hypothesis on IT references; stress-test rewrite score attribution."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from resolvedesk.reliable_retrieval import merge_query_hits
from resolvedesk.retrieval import HybridKnowledge, LocalEmbedding, evidence_sufficient
from resolvedesk.store import Principal, Store
from tools import audit_manual_rank_stages
from tools.compare_public_manual import ROOT, digest, write_new


def check(kb):
    contract_path = ROOT/"evaluation/iteration3_knowledge_contract.json"
    contract = json.loads(contract_path.read_bytes())
    for path, expected in contract["sha256"].items():
        if digest((ROOT/path).read_bytes()) != expected:
            raise ValueError("Frozen IT document or labels changed: " + path)
    catalog = json.loads((ROOT/"knowledge/reference/catalog.json").read_bytes())
    cases = json.loads((ROOT/"evaluation/iteration3_retrieval_holdout.json").read_bytes())["cases"]
    staff, employee = Principal("rank-transfer","editor","support"), Principal("rank-transfer","employee","user")
    docs = [{key:value for key,value in d.items() if key != "path"} |
            {"content":(ROOT/d["path"]).read_text("utf-8")} for d in catalog["documents"]]
    kb.add_many(staff, docs)
    for row in kb.publications(staff):
        kb.publication_action(staff,row["document_id"],"publish",row["version"],row["revision"],"Transfer check")
    # Identical off-topic query for every case. Models and production rewrite frequencies are outside this test.
    drift = "VPN 连接失败，请检查账号和网络设置"
    off_topic = kb.search(employee,drift,6)
    if off_topic["degraded"]:
        raise ValueError("Incomplete semantic retrieval")
    rows, vectors = [], {}
    for case in cases:
        query = case["query"]
        original = kb.search(employee,query,6)
        if original["degraded"]:
            raise ValueError("Incomplete semantic retrieval")
        top = original["items"][:5]
        order = audit_manual_rank_stages.heading_order(kb.embedding,[h["section"] for h in top],query,vectors)
        expected = set(case["relevant_documents"])
        def rank(indices):
            return next((r for r,i in enumerate(indices,1) if top[i]["document_id"] in expected), None)
        merged = merge_query_hits([original,off_topic], 5)
        legacy_hits = {h["citation"]:h for response in (original,off_topic) for h in response["items"]}
        old = [legacy_hits[h["citation"]] for h in merged]
        rows.append(dict(id=case["id"], expected_documents=sorted(expected), query=query,
                         native_rank=rank(range(len(top))), heading_rank=rank(order),
                         expected_sufficiency=case["expect_sufficient"],
                         legacy_sufficiency=evidence_sufficient(query,old),
                         original_score_sufficiency=evidence_sufficient(query,merged)))
    positives = [r for r in rows if r["expected_documents"]]
    def gate(key):
        return dict(allowed_positive=sum(r[key] and r["expected_sufficiency"] for r in rows),
                    allowed_negative=sum(r[key] and not r["expected_sufficiency"] for r in rows))
    return dict(method="Frozen IT acceptance questions. Exact E5+BM25 over isolated SQLite, published tenant data. "
                       "Title experiment ranks identical top five by the previously fixed rule. Separate stress arm "
                       "fuses the same original six and six hits of a fixed off-topic rewrite, holding all ranks "
                       "constant and comparing score attribution. Document labels do not judge generated answers.",
                contract_sha256=digest(contract_path.read_bytes()),encoder=kb.embedding.identity,
                heading_scorer_sha256=digest(Path(audit_manual_rank_stages.__file__).read_bytes()),
                documents=len(docs),questions=len(cases),positives=len(positives),rewrite=drift,
                native_top1=sum(r["native_rank"]==1 for r in positives),heading_top1=sum(r["heading_rank"]==1 for r in positives),
                native_top5=sum(bool(r["native_rank"]) for r in positives),heading_top5=sum(bool(r["heading_rank"]) for r in positives),
                old_gate=gate("legacy_sufficiency"),current_gate=gate("original_score_sufficiency"),rows=rows)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args=parser.parse_args()
    if args.out.exists():
        parser.error("Choose a new output path")
    with TemporaryDirectory(prefix="rd-rank-transfer-") as folder:
        store=Store(Path(folder)/"isolated.sqlite3")
        try:
            result=check(HybridKnowledge(store, LocalEmbedding(ROOT/"data/models/multilingual-e5-small")))
        finally:
            store.close()
    write_new(args.out,result)
    print({k:v for k,v in result.items() if k not in {"rows","method"}})
