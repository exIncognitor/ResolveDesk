"""Positive in-domain controls and single-chunk section reads, separate from the initial scored suites."""
import argparse
import asyncio
import hashlib
from pathlib import Path
import logging
import uuid

from tools.evaluate_flash_dec03 import (
    ROOT, SUPPORT, HybridKnowledge, LocalEmbedding, Store, dataset, digest, fixtures, rag_pair, save,
)


class FirstRead:
    def __init__(self,kb,query,k):
        self.kb,self.query,self.k=kb,query,k

    def search(self,actor,q,k):
        return self.kb.search(actor,q,self.k if q==self.query else k)

    def citation_context(self,*args):
        return self.kb.citation_context(*args)

    def validate_citations(self,*args):
        return self.kb.validate_citations(*args)


async def run(folder):
    manual_set="diagnostic_cross_chunk_transfer"
    natural_set="diagnostic_flash_network_dec03_v1"
    jobs=[(natural_set,c,v) for c in dataset(natural_set)["cases"] for v in ("natural","masked")]
    jobs.extend((manual_set,c,"top1") for c in dataset(manual_set)["cases"] if c["expect"]=="answer")
    docs=fixtures()+dataset("diagnostic_cross_chunk_v1")["manuals"]
    pool={d["document_id"]:d for d in docs}
    for _,case,_ in jobs:
        gold=[pool[k] for k in case["documents"]]
        assert all("network_endpoint" in d["metadata"]["domains"] for d in gold)
        assert any(a in d["content"] for d in gold for a in case["anchors"])
    folder.mkdir(parents=True,exist_ok=False)
    save(folder/"manifest.json",{"model":"deepseek-flash","endpoint":"https://api.deepseek.com/anthropic",
        "arms":"same scope, citations and question; single read vs production bounded adaptive policy",
        "first_k":{"natural":8,"masked":8,"top1":1},"documents_hash":digest(docs),
        "inputs":{n:digest(dataset(n)) for n in (manual_set,natural_set)},
        "evaluator_sha256":hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "units":[[n,c["id"],v] for n,c,v in jobs]})
    scratch=ROOT/".codex-runtime"/("network-controls-"+uuid.uuid4().hex)
    scratch.mkdir()
    store=Store(scratch/"fixtures.sqlite3")
    try:
        kb=HybridKnowledge(store,LocalEmbedding(ROOT/"data/models/multilingual-e5-small"))
        for pos in range(0,len(docs),8):kb.add_many(SUPPORT,docs[pos:pos+8])
        for d in kb.publications(SUPPORT):
            kb.publication_action(SUPPORT,d["document_id"],"publish",d["version"],d["revision"],"Synthetic controls")
        sem=asyncio.Semaphore(4)
        async def measure(i,name,c,v):
            async with sem:
                initial_k=1 if v=="top1" else 8
                data=await rag_pair(FirstRead(kb,c["query"],initial_k),c,v,i//2+i%2,"official")
                save(folder/f"{i:03}.json",data|{"suite":name,"id":c["id"],"first_k":initial_k})
        await asyncio.gather(*(measure(i,*job) for i,job in enumerate(jobs)))
    finally:store.close()


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--live",required=True,action="store_true")
    p.add_argument("--output",required=True,type=Path)
    logging.disable(logging.INFO)
    asyncio.run(run(p.parse_args().output))
