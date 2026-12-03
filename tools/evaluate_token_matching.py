"""Paired reranking experiment with token-level matching from the installed E5 encoder."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time

import numpy as np

from resolvedesk.retrieval import HybridKnowledge, LocalEmbedding
from resolvedesk.store import Principal, Store
from tools.benchmark_pdf_pages import SUITES, body
from tools.compare_public_manual import ROOT, digest, match, write_new
from tools.prepare_pdf_manual import read_manual


class TokenScorer:
    """Mean of query tokens' best passage-token cosines, before E5 mean pooling."""

    def __init__(self, model):
        self.model = model
        self.passages = {}
        self.inputs = {s.name for s in model.session.get_inputs()}

    def tokens(self, text, prefix):
        full = prefix + text
        encoded = self.model.tokenizer.encode(full)
        ids = np.asarray([encoded.ids], dtype=np.int64)
        mask = np.asarray([encoded.attention_mask], dtype=np.int64)
        inputs = {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)}
        hidden, *_ = self.model.session.run(None, {k: inputs[k] for k in self.inputs})
        positions = [i for i, (start, end) in enumerate(encoded.offsets)
                     if end > len(prefix) and not encoded.special_tokens_mask[i] and mask[0, i]
                     and any(c.isalnum() for c in full[max(start, len(prefix)):end])]
        vectors = hidden[0, positions]
        return vectors / np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-12)

    def score(self, query, passages):
        q = self.tokens(query, "query: ")
        scores = []
        for text in passages:
            if text not in self.passages:
                self.passages[text] = self.tokens(text, "passage: ")
            p = self.passages[text]
            scores.append(float((q @ p.T).max(axis=1).mean()) if len(q) and len(p) else 0.)
        return scores


def measure(case, hits, scorer):
    scores = scorer.score(case["query"], [h["section"] + "\n" + h["content"] for h in hits])
    original = list(range(len(hits)))
    order = sorted(original, key=lambda i: -scores[i])
    position = {index: rank for rank, index in enumerate(order)}
    # Give the two ranks equal weights; ties retain the original position.
    fused = sorted(original, key=lambda i: i + position[i])
    def first(indices):
        return next((r for r, i in enumerate(indices, 1) if hits[i]["relevant"]), None)
    return {"id": case["id"], "baseline": first(original), "maxsim": first(order), "blend": first(fused),
            "candidates": [{k: v for k, v in h.items() if k != "content"} for h in hits],
            "maxsim_scores": scores, "maxsim_order": [i + 1 for i in order], "blend_order": [i + 1 for i in fused]}


def summarize(rows):
    result = {}
    for kind in ("baseline", "maxsim", "blend"):
        ranks = [r[kind] for r in rows]
        result[kind] = {"top1": ranks.count(1), "top5": sum(bool(r) for r in ranks),
                        "mrr_at_5": sum(1 / r for r in ranks if r) / len(rows),
                        "gained_top1": [r["id"] for r in rows if r["baseline"] != 1 and r[kind] == 1],
                        "lost_top1": [r["id"] for r in rows if r["baseline"] == 1 and r[kind] != 1]}
    return result


def frozen_pdf(pdf, scorer):
    capture_path = ROOT / "reports/pm0056-pdf-pages.json"
    capture = json.loads(capture_path.read_bytes())
    manual = read_manual(pdf)
    observed = capture["page_bookmarks"]
    assert manual.sha256 == capture["pdf_sha256"] and scorer.model.identity == observed["embedding"]
    content = manual.markdown(bookmarks=True)
    assert digest(content.encode()) == observed["content_sha256"]
    cases = []
    for suite in SUITES:
        raw = (ROOT / "evaluation" / (suite + ".json")).read_bytes()
        assert digest(raw) == capture["suite_sha256"][suite]
        cases.extend(json.loads(raw)["cases"])
    rows = []
    for case, row in zip(cases, observed["rows"], strict=True):
        assert row["id"] == case["id"]
        hits = []
        for h in row["hits"]:
            text = content[h["start"]:h["end"]]
            assert digest(text.encode()) == h["sha256"] and match(case, body(text)) == h["matched_alternative"]
            hits.append({"section": h["section"], "sha256": h["sha256"], "content": text,
                         "relevant": h["matched_alternative"] is not None})
        rows.append(measure(case, hits, scorer))
    return {"frozen_evidence_sha256": digest(capture_path.read_bytes()), "metrics": summarize(rows), "rows": rows}


def it_references(kb, scorer):
    catalog_path = ROOT / "knowledge/reference/catalog.json"
    contract_path = ROOT / "evaluation/iteration3_knowledge_contract.json"
    contract = json.loads(contract_path.read_bytes())
    for path, expected in contract["sha256"].items():
        assert digest((ROOT / path).read_bytes()) == expected
    docs = []
    for entry in json.loads(catalog_path.read_bytes())["documents"]:
        doc = dict(entry)
        doc["content"] = (ROOT / doc.pop("path")).read_text("utf-8")
        docs.append(doc)
    staff = Principal("rank-transfer", "editor", "support")
    employee = Principal("rank-transfer", "employee", "user")
    kb.add_many(staff, docs)
    for row in kb.publications(staff):
        kb.publication_action(staff, row["document_id"], "publish", row["version"], row["revision"], "Transfer check")
    dataset = json.loads((ROOT / "evaluation/iteration3_retrieval_holdout.json").read_bytes())
    rows, unsupported = [], []
    for case in dataset["cases"]:
        found = kb.search(employee, case["query"], 5)
        assert not found["degraded"]
        if not case["relevant_documents"]:
            unsupported.append({"id": case["id"], "baseline_evidence_sufficient": found["evidence_sufficient"]})
            continue
        hits = [{"section": h["section"], "content": h["content"], "sha256": digest(h["content"].encode()),
                 "document_id": h["document_id"], "relevant": h["document_id"] in case["relevant_documents"]}
                for h in found["items"]]
        rows.append(measure(case, hits, scorer))
    return {"contract_sha256": digest(contract_path.read_bytes()), "metrics": summarize(rows), "rows": rows,
            "unsupported": unsupported}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pdf", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists():
        parser.error("Choose a new report path")
    model = LocalEmbedding(ROOT / "data/models/multilingual-e5-small")
    scorer = TokenScorer(model)
    began = time.monotonic()
    report = {"encoder": model.identity, "scorer_sha256": digest(Path(__file__).read_bytes()),
              "method": "Identical top-five per query. Untrained late interaction on normalized E5 hidden tokens; "
                        "skip prompt prefix, special tokens, punctuation and padding. Equal-rank blend retains "
                        "native order on ties. No external model, answer generation, or altered evidence gate."}
    report["pdf"] = frozen_pdf(args.pdf, scorer)
    with TemporaryDirectory(prefix="rd-token-ranking-") as temp:
        store = Store(Path(temp) / "isolated.sqlite3")
        try:
            report["it"] = it_references(HybridKnowledge(store, model), scorer)
        finally:
            store.close()
    report["elapsed_seconds"] = round(time.monotonic() - began, 3)
    write_new(args.out, report)
    print({k: {m: v["top1"] for m, v in report[k]["metrics"].items()} for k in ("pdf", "it")})
