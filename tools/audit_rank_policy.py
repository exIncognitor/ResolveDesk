"""Same corpus and channel shortlists for every policy. Run as a module."""
import argparse
import gzip
import json
from pathlib import Path

import numpy as np

from tools.evaluate_public_it import BM25Index, LocalEmbedding, ROOT, chinese, encode, fingerprint, rrf, summarize


def main(folder, vectors_path=None):
    folder.mkdir(exist_ok=False, parents=True)
    passages,cases,meta=chinese()
    new=ROOT/"evaluation/rank_followup_v1.json"
    cases.extend(dict(id=f"followup-{i:02}",group="followup",query=q,relevant=[doc])
                 for i,(q,doc) in enumerate(json.loads(new.read_bytes()),1))
    owners,texts=zip(*passages)
    assert all(set(c["relevant"]) <= set(owners) for c in cases)
    encoder=LocalEmbedding(ROOT/"data/models/multilingual-e5-small")
    vectors=np.load(vectors_path,allow_pickle=False) if vectors_path else encode(encoder,texts)
    assert vectors.shape==(len(texts),384)
    # Quantized ONNX results depend on the padded batch. Preserve the frozen
    # evaluation's original query batches when adding the new suite.
    queries=np.concatenate([encode(encoder,[r["query"] for r in cases if (r["group"]=="followup")==new_set],query=True)
                            for new_set in (False,True)])
    index=BM25Index(texts)
    rows=[]
    with gzip.open(folder/"rankings.jsonl.gz","xt",encoding="utf8") as out:
        out.write(json.dumps({"passages":[[d,t[:180]] for d,t in passages]},ensure_ascii=False)+"\n")
        for c,query in zip(cases,queries,strict=True):
            s=index.matching_scores(c["query"])
            sparse=sorted(s,key=lambda i:(-s[i],i))[:40]
            dense=np.argsort(-(vectors @ query),kind="stable")[:40].tolist()
            channels=[sparse,dense]
            ranks={"bm25":sparse,"e5":dense}
            for k in (60,8,1):
                ranks[f"rrf{k}"]=rrf(channels,k)[0]
            docs={mode:list(dict.fromkeys(owners[i] for i in rank)) for mode,rank in ranks.items()}
            docs["document_rrf"]=rrf([docs["bm25"],docs["e5"]])[0]
            out.write(json.dumps(dict(id=c["id"],query=c["query"],gold=c["relevant"],
                passage_ranks=ranks,document_ranks=docs),ensure_ascii=False)+"\n")
            rows.append(c|{"top5":{k:v[:5] for k,v in docs.items()},
                "first_gold_document":{k:next((i for i,d in enumerate(v,1) if d in c["relevant"]),None) for k,v in docs.items()},
                "first_gold_passage":{k:next((i for i,p in enumerate(v,1) if owners[p] in c["relevant"]),None) for k,v in ranks.items()}})
    result={}
    for group,batch in [("original",[r for r in rows if r["group"]!="followup"]),
                        ("followup",[r for r in rows if r["group"]=="followup"])]:
        metrics=summarize(batch)
        for mode,m in metrics.items():
            def hit(row,key):return bool(set(row["relevant"]) & set(row["top5"][key]))
            m["recovered"]=[r["id"] for r in batch if not hit(r,"rrf60") and hit(r,mode)]
            m["lost"]=[r["id"] for r in batch if hit(r,"rrf60") and not hit(r,mode)]
        result[group]=metrics
    report=dict(design=meta,followup_sha256=fingerprint(new),model=encoder.identity,metrics=result,
                rows=rows,trace="rankings.jsonl.gz",trace_sha256=fingerprint(folder/"rankings.jsonl.gz"))
    with (folder/"summary.json").open("x",encoding="utf8") as out:json.dump(report,out,ensure_ascii=False,indent=1)
    for group,metrics in result.items():
        print(group,{k:(v["hits"],round(v["mrr_at_5"],4),v["lost"]) for k,v in metrics.items()})
    for row in rows:
        if row["relevant"] and row["group"]!="followup" and not set(row["relevant"]) & set(row["top5"]["rrf60"]):
            print(row["id"],row["first_gold_document"])

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder",type=Path)
    parser.add_argument("--freshly-encoded-passages",type=Path,help="Temporary vectors in exactly chinese() order from this run")
    args=parser.parse_args()
    main(args.folder,args.freshly_encoded_passages)
