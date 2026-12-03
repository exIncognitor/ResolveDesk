"""Compare all-library and document-scoped search in the same two-manual index."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import uuid

import httpx

from resolvedesk.retrieval import HybridKnowledge, LocalEmbedding
from resolvedesk.settings import ROOT, ServiceSettings
from resolvedesk.store import Principal, Store
from resolvedesk.vectors import ChromaVectors
from tools.compare_public_manual import digest, match, summarize, write_new


SUITES = ("pm0056","pm0056_transfer","ds13560","pm0056_section_holdout")


def compare(kb):
    reader, staff = Principal("benchmark","reader","employee"), Principal("benchmark","reviewer","support")
    sources, suites = {}, []
    for name in SUITES:
        path = ROOT/"evaluation"/f"public_manual_{name}.json"
        suite = json.loads(path.read_bytes())
        suites.append((path,suite))
        doc = suite["document"]
        if doc in sources:
            if digest(sources[doc].encode())!=suite["sha256"]:
                raise ValueError("Different editions in one suite")
            continue
        raw = httpx.get(suite["source"],timeout=30).raise_for_status().content
        if digest(raw)!=suite["sha256"]:
            raise ValueError("Public source changed")
        sources[doc] = raw.decode()
        result = kb.add(staff,doc,suite.get("title","意法半导体 PM0056_CortexM3_F1-F2 编程手册"),sources[doc],
                        metadata={"material_type":"technical_reference","source_urls":[suite.get("publisher_url",
                                  "https://www.st.com/resource/en/programming_manual/pm0056.pdf")],
                                  "applicability":suite.get("applicability",["STM32 Cortex-M3"]),"domains":["device_service"],
                                  "source_checked_on":"2026-11-27","effective_from":1,"expires_at":4102444700})
        kb.publication_action(staff,doc,"publish",result["version"],1,"Isolated public manual comparison")
    results = []
    for path, suite in suites:
        doc = suite["document"]
        arms = {"global":[],"scoped":[]}
        for n,case in enumerate(suite["cases"]):
            for arm in (["global","scoped"] if n%2==0 else ["scoped","global"]):
                data = kb.search(reader,case["query"],5,document_id=doc if arm=="scoped" else None)
                if data["degraded"]:
                    raise ValueError("Unexpected degraded search")
                hits = []
                for h in data["items"]:
                    if h["content"]!=sources[h["document_id"]][h["start"]:h["end"]] or (arm=="scoped" and h["document_id"]!=doc):
                        raise ValueError("Wrong source or document")
                    hits.append(dict(citation=h["citation"],document_id=h["document_id"],start=h["start"],end=h["end"],
                                     content_sha256=digest(h["content"].encode()),matched_alternative=
                                     match(case,h["content"]) if h["document_id"]==doc else None))
                arms[arm].append(dict(id=case["id"],hits=hits))
        results.append(dict(suite=path.name,suite_sha256=digest(path.read_bytes()),document=doc,
                            **{arm:dict(metrics=summarize(rows),rows=rows) for arm,rows in arms.items()}))
    return dict(method="Same two published editions in one index, actual Chroma HNSW, local E5, temporary SQLite authoritative store. Identical questions, top five and grading in each arm, wrong manual cannot pass. Full stack PostgreSQL and Redis are checked separately.",
                source_sha256={doc:digest(text.encode()) for doc,text in sources.items()},chunks=kb.vector_index.count(),
                encoder=kb.embedding.identity,suites=results)


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,required=True)
    args=parser.parse_args()
    if args.out.exists():
        raise FileExistsError("Choose a new output path")
    model = LocalEmbedding(ROOT/"data/models/multilingual-e5-small")
    collection = "scope-"+uuid.uuid4().hex
    with TemporaryDirectory(prefix="resolvedesk-two-manuals-") as directory:
        store = Store(Path(directory)/"manuals.sqlite3")
        vectors = ChromaVectors(ServiceSettings.load().chroma_url,model.identity,collection=collection)
        try:
            report = compare(HybridKnowledge(store,model,vectors))
        finally:
            try:
                entry = vectors.request("GET",vectors.base+"/"+collection)
                if entry["id"]!=vectors.path.rsplit("/",1)[-1] or entry["name"]!=collection:
                    raise RuntimeError("Unexpected collection")
                vectors.request("DELETE",vectors.base+"/"+collection)
            finally:
                store.close()
                vectors.close()
    write_new(args.out,report)
