"""Score query-directed evidence selection on unchanged, hash-checked search responses."""
import argparse
import json
from pathlib import Path

import httpx

from tools import evidence_order
from tools.compare_public_manual import ROOT, digest, match, summarize, write_new


def replay(suite_file, capture_file, http):
    suite, capture = [json.loads(p.read_bytes()) for p in (suite_file, capture_file)]
    raw = http.get(suite["source"]).raise_for_status().content
    if not (digest(raw) == suite["sha256"] == capture["manual_sha256"]
            and digest(suite_file.read_bytes()) == capture["suite_sha256"]):
        raise ValueError("Wrong capture or source")
    source = raw.decode()
    rows, changes = [], []
    for case, row in zip(suite["cases"], capture["local"]["rows"], strict=True):
        if case["id"] != row["id"]:
            raise ValueError("Cases drifted")
        hits = list(row["hits"])
        candidates = []
        for hit in hits:
            text = source[hit["start"]:hit["end"]]
            if digest(text.encode()) != hit["content_sha256"] or match(case,text) != hit["matched_alternative"]:
                raise ValueError("Evidence drifted")
            candidates.append(dict(content=text, section=hit["section"], document_id=suite["document"],
                                   version=suite["sha256"]))
        pos = evidence_order.prefer_requested_evidence(case["query"], candidates)
        if pos:
            selected = hits.pop(pos)
            hits.insert(0, selected)
            changes.append(dict(case=row["id"], previous_position=pos+1, promoted_citation=selected["id"]))
        rows.append(dict(id=row["id"], hits=hits))
    return dict(suite=suite_file.name, suite_sha256=digest(suite_file.read_bytes()), capture=capture_file.name,
                capture_sha256=digest(capture_file.read_bytes()), baseline=summarize(capture["local"]["rows"]),
                selected=summarize(rows), peer=capture["peer"], changes=changes)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pair", nargs=2, type=Path, action="append", required=True, metavar=("SUITE", "CAPTURE"))
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists():
        raise FileExistsError("Choose a new output path")
    with httpx.Client(timeout=30) as http:
        data = [replay(suite, capture, http) for suite, capture in args.pair]
    write_new(args.out, dict(method="Same five original candidates, document, text, and relevance labels. Only rank can change.",
                             scorer_sha256=digest(Path(evidence_order.__file__).read_bytes()), suites=data))
    for item in data:
        print(item["suite"], item["baseline"]["hit_at_1"], item["selected"]["hit_at_1"], item["changes"])
