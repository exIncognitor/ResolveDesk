"""Replay frozen public rank traces and test a title-based rerank on the local top five."""
import argparse
from collections import Counter
import json
from pathlib import Path
import re

from resolvedesk.retrieval import LocalEmbedding
from tools.compare_public_manual import ROOT, digest, write_new


PAIRS = [
    ("pm0056", "public-pm0056-parent-index", "public-pm0056-peer"),
    ("pm0056_transfer", "public-pm0056-transfer-parent-index", "public-pm0056-transfer-peer"),
    ("ds13560", "public-ds13560-parent", "public-ds13560-peer"),
    ("pm0056_section_holdout", "public-pm0056-section-holdout-native", "public-pm0056-section-holdout-peer"),
]


def heading_order(encoder, headings, query, vectors):
    """Equal-weight RRF of native position and query-to-section cosine; equal titles tie."""
    missing = [h for h in dict.fromkeys(headings) if h not in vectors]
    if missing:
        vectors.update(zip(missing, encoder.embed(missing), strict=True))
    q, = encoder.embed([query], query=True)
    similarities = [sum(a*b for a,b in zip(q, vectors[h], strict=True)) for h in headings]
    ranks = [1 + sum(other > score for other in similarities) for score in similarities]
    return sorted(range(len(headings)), key=lambda i: -(1/(61+i) + 1/(60+ranks[i])))


def peer_positions(hits):
    positions = []
    for index, h in enumerate(hits, 1):
        fusion = [int(m[1]) for r in h["reasons"] if (m := re.fullmatch(r"融合：第 (\d+)（.*）", r))]
        rerank = [int(m[1]) for r in h["reasons"] if (m := re.fullmatch(r"重排：第 (\d+)（.*），.*", r))]
        if len(fusion) != 1 or rerank != [index]:
            raise ValueError(f"Unknown public rank trace for {h['id']}")
        positions.append(fusion[0])
    if min(positions) < 1 or len(set(positions)) != len(positions):
        raise ValueError("Inconsistent fusion ranks")
    return positions


def audit(encoder):
    vectors, rows, inputs = {}, [], {}
    for suite_id, local_id, peer_id in PAIRS:
        suite_path = ROOT / f"evaluation/public_manual_{suite_id}.json"
        paths = [suite_path, ROOT/f"reports/{local_id}.json", ROOT/f"reports/{peer_id}.json"]
        suite, native, peer = [json.loads(p.read_bytes()) for p in paths]
        inputs.update({p.relative_to(ROOT).as_posix(): digest(p.read_bytes()) for p in paths})
        if not (inputs[suite_path.relative_to(ROOT).as_posix()] == native["suite_sha256"] == peer["suite_sha256"]
                and suite["sha256"] == peer["source_sha256"] == native["manual_sha256"]
                and native["local"]["embedding"] == encoder.identity
                and peer["generation"] == suite["peer_generation"]):
            raise ValueError("Different capture, labels, encoder or source edition")
        for question, original, reference in zip(suite["cases"], native["local"]["rows"], peer["rows"], strict=True):
            if not question["id"] == original["id"] == reference["id"]:
                raise ValueError("Mismatched case order")
            hits = original["hits"]
            order = heading_order(encoder, [h["section"] for h in hits], question["query"], vectors)
            def first_hit(indices):
                return next((n for n,i in enumerate(indices,1) if hits[i]["matched_alternative"] is not None), None)
            positions = peer_positions(reference["hits"])
            before = reference["hits"][positions.index(1)] if 1 in positions else None
            rows.append(dict(suite=suite_id, case=question["id"], query=question["query"],
                             native_rank=first_hit(range(len(hits))), heading_rank=first_hit(order),
                             heading_original_positions=[i+1 for i in order], peer_fusion_positions=positions,
                             peer_before=(before["matched_alternative"] is not None) if before is not None else None,
                             peer_after=reference["hits"][0]["matched_alternative"] is not None))
    def summary(group):
        known = [r for r in group if r["peer_before"] is not None]
        counts = Counter((r["peer_before"],r["peer_after"]) for r in known)
        lo = sum(r["peer_before"] for r in known)
        return dict(n=len(group), native_top1=sum(r["native_rank"] == 1 for r in group),
                    heading_top1=sum(r["heading_rank"] == 1 for r in group),
                    native_top5=sum(r["native_rank"] is not None for r in group),
                    heading_top5=sum(r["heading_rank"] is not None for r in group),
                    peer_fusion_top1_bounds=[lo,lo+len(group)-len(known)],
                    peer_final_top1=sum(r["peer_after"] for r in group), peer_trace_known=len(known),
                    known_improved=counts[False,True],known_regressed=counts[True,False])
    return dict(method="Same fixed queries and local single-manual top five. Equal-weight RRF of native rank and "
                       "E5 section-heading rank. Only public final five peer hits are visible. A missing fusion "
                       "winner is unknown. Peer traces are service-reported, not a rerun with ranking disabled.",
                encoder=encoder.identity, inputs=inputs, scorer_sha256=digest(Path(__file__).read_bytes()), all=summary(rows),
                suites={s:summary([r for r in rows if r["suite"]==s]) for s,_,_ in PAIRS}, rows=rows)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args=parser.parse_args()
    if args.out.exists():
        parser.error("Choose a new output path")
    result=audit(LocalEmbedding(ROOT/"data/models/multilingual-e5-small"))
    write_new(args.out,result)
    print(result["all"])
