"""Recount a saved conflict/fact suite against its frozen questions and source passages."""
import argparse
import hashlib
import json
from pathlib import Path

from resolvedesk.retrieval import markdown_chunks
from tools.evaluate_flash_service import ROOT, fixtures


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def audit(path):
    report = json.loads(path.read_bytes())
    source = (ROOT / "evaluation" / Path(report["dataset"]).name).read_bytes()
    if sha256(source) != report["dataset_sha256"]:
        raise ValueError("Question set differs from the recorded run")
    docs = {d["document_id"]:d["content"] for d in fixtures()}
    if {k:sha256(v.encode()) for k,v in docs.items()} != report["fixture_sha256"]:
        raise ValueError("Knowledge snapshot differs from the recorded run")
    chunks = {(doc,sha256(c["content"].encode())):c["content"] for doc,text in docs.items()
              for c in markdown_chunks(text)}
    dataset = json.loads(source)
    cases = {c["id"]:c for c in dataset["dialog_cases"]}
    result = report["result"]
    rows = result["results"]
    if len(rows) != len(cases) or {c["test_id"] for c in rows} != set(cases):
        raise ValueError("Wrong or duplicate case IDs")
    counts = dict.fromkeys(("retrieved","cited","mentioned","grounded"),0)
    turns = []
    observed_facts = 0
    for row in rows:
        expected = cases[row["test_id"]]["turns"]
        for n,turn in enumerate(row["turns"],1):
            if turn["turn"] != n or n > len(expected):
                raise ValueError("Unexpected turn order")
            turns.append(turn)
            labels = {f["id"]:f for f in expected[n-1].get("facts",[])}
            measured = turn["fact_witnesses"]
            if len(measured) != len(labels) or {f["id"] for f in measured} != set(labels):
                raise ValueError("Missing or extra fact measurement")
            for fact in measured:
                observed_facts += 1
                sources = labels[fact["id"]]["sources"]
                for witness in fact["retrieved"] + fact["cited"]:
                    text = chunks[witness["document_id"],witness["chunk_sha256"]]
                    start,end = witness["start"],witness["end"]
                    if (not 0 <= start < end <= len(text) or
                            {"document_id":witness["document_id"],"excerpt":text[start:end]} not in sources):
                        raise ValueError("Offset does not resolve to an annotated source excerpt")
                for key in counts:
                    counts[key] += bool(fact[key])
    requested_turns = [t for c in cases.values() for t in c["turns"]]
    return dict(cases=len(cases), execution_cases=sum(bool(c.get("deterministic_passed")) for c in rows),
                passed_cases=sum(c["passed"] for c in rows), turns=len(requested_turns), observed_turns=len(turns),
                execution_turns=sum(t["deterministic_passed"] for t in turns), passed_turns=sum(t["passed"] for t in turns),
                requested_facts=sum(len(t.get("facts",[])) for t in requested_turns), observed_facts=observed_facts,
                facts=counts, evaluation_errors=result["evaluation_errors"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", nargs="+", type=Path)
    for report_path in parser.parse_args().reports:
        print(report_path.name, json.dumps(audit(report_path), ensure_ascii=False))
