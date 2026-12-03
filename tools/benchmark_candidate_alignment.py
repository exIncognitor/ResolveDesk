"""Compare the old dense scan and the indexed hot candidate path on identical inputs."""
import argparse
import hashlib
import json
import math
import random
import statistics
import time
from pathlib import Path

from resolvedesk.retrieval import BM25Index, rrf, terms


def dense_reference(index, query):
    scores = [0.] * len(index.lengths)
    for term in set(terms(query)):
        posting = index.postings.get(term, ())
        idf = math.log(1 + (len(scores)-len(posting)+.5)/(len(posting)+.5))
        for i,frequency in posting:
            scores[i] += idf*frequency*2.2/(frequency+1.2*(.25+.75*index.lengths[i]/index.average))
    return scores


def run(size, samples):
    rng = random.Random(107)
    ids = [f"{i:024x}" for i in range(size)]
    started = time.perf_counter()
    index = BM25Index(f"code-{i % 2048} platform-{i % 7}" for i in range(size))
    positions = {key:i for i,key in enumerate(ids)}
    setup_seconds = time.perf_counter() - started
    timings = {"dense":[],"indexed":[]}
    digest = hashlib.sha256()
    for turn in range(samples):
        query = f"code-{rng.randrange(2048)}"
        hits = {ids[i]:rng.random() for i in rng.sample(range(size),40)}
        ranked = {}
        for mode in (("dense","indexed") if turn%2 else ("indexed","dense")):
            start = time.perf_counter_ns()
            if mode == "dense":
                scores = dense_reference(index,query)
                lexical = sorted((i for i in range(size) if scores[i] > 0),key=lambda i:(-scores[i],ids[i]))[:40]
                semantic = {i:hits[key] for i,key in enumerate(ids) if key in hits}
            else:
                scores = index.matching_scores(query)
                lexical = sorted(scores,key=lambda i:(-scores[i],ids[i]))[:40]
                semantic = {positions[key]:score for key,score in hits.items()}
            ann = sorted(semantic,key=lambda i:(-semantic[i],ids[i]))
            order,_ = rrf((lexical,ann))
            timings[mode].append((time.perf_counter_ns()-start)/1e6)
            ranked[mode] = order[:5]
        if ranked['dense'] != ranked['indexed']:
            raise AssertionError(f"Top 5 differed at turn {turn}")
        digest.update(json.dumps(ranked['dense']).encode())
    return {"chunks":size,"queries":samples,"setup_seconds":setup_seconds,"top5_sha256":digest.hexdigest(),
            "identical_top5":samples,"timings_ms":{k:{"p50":statistics.median(v),"p95":sorted(v)[(95*len(v)+99)//100-1]} for k,v in timings.items()}}


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,required=True)
    args=parser.parse_args()
    report={"scope":"CPU hot stage only: synthetic selective code tokens, 40 precomputed ANN hits, no database, model, network, ACL lookup or index rebuild. Dense reference materializes all lexical scores and scans all chunk IDs.",
            "profiles":[run(size,48) for size in (10000,100000,657000)]}
    with args.out.open("x",encoding="utf-8") as output:
        json.dump(report,output,ensure_ascii=False,indent=2)
        output.write("\n")
    print(json.dumps(report["profiles"]))
