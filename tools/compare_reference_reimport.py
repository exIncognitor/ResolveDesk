"""Observe a literal replay of one knowledge import, including user-visible state."""
import argparse
import hashlib
import importlib.util
import json
import tempfile
import threading
import uuid
from pathlib import Path

import chromadb

from resolvedesk.retrieval import HybridKnowledge, LocalEmbedding
from resolvedesk.settings import ROOT
from resolvedesk.store import Principal, Store
from tools.compare_reference_retrieval import MatchedEncoder


class MeasuredEncoder(LocalEmbedding):
    passage_calls = 0

    def embed(self, texts, query=False):
        if not query:
            self.passage_calls += 1
        return super().embed(texts, query)


def compare(reference_path):
    spec=importlib.util.spec_from_file_location("reimport_reference",reference_path)
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    manual=json.loads((ROOT/"evaluation/diagnostic_cross_chunk_v1.json").read_bytes())["manuals"][0]
    encoder=MeasuredEncoder(ROOT/"data/models/multilingual-e5-small")
    client=chromadb.EphemeralClient(settings=chromadb.Settings(anonymized_telemetry=False))
    name="reimport-"+uuid.uuid4().hex
    collection=client.create_collection(name,embedding_function=MatchedEncoder(encoder))
    reference=module.KnowledgeBase.__new__(module.KnowledgeBase)
    reference._collection=collection
    reference._write_lock=threading.RLock()
    try:
        record={key:manual[key] for key in ("document_id","title","content")}
        reference.add_documents([record])
        before=sorted(collection.get()["ids"])
        first_calls=encoder.passage_calls
        reference.add_documents([record])
        reference_retry_calls=encoder.passage_calls-first_calls
        after=sorted(collection.get()["ids"])
    finally:
        client.delete_collection(name)

    staff=Principal("sandbox","teacher","support")
    reader=Principal("sandbox","reader","employee")
    with tempfile.TemporaryDirectory(prefix="resolvedesk-reimport-") as sandbox:
        store=Store(Path(sandbox)/"isolated.sqlite3")
        try:
            kb=HybridKnowledge(store,encoder)
            kb.add_many(staff,[manual])
            draft,=kb.publications(staff)
            kb.publication_action(staff,manual["document_id"],"publish",draft["version"],draft["revision"],"Synthetic review")
            def snapshot():
                row,=kb.publications(staff)
                return {"state":row["state"],"revision":row["revision"],"version":row["version"],
                        "visible_chunks":kb.stats(reader)["total_chunks"]}
            published=snapshot()
            before_retry=encoder.passage_calls
            retry=kb.add_many(staff,[manual])
            current_retry_calls=encoder.passage_calls-before_retry
            replayed=snapshot()
        finally:
            store.close()
    return {"reference_source_sha256":hashlib.sha256(reference_path.read_bytes()).hexdigest(),
            "scenario":"Same principal, document ID, title, text and metadata. One sequential replay. "
                       "Current project uses isolated SQLite and local E5. Reference uses its original add_documents with ephemeral Chroma and the same E5.",
            "reference":{"chunks_before":len(before),"chunks_after":len(after),"unchanged_ids":before==after,
                         "retry_passage_encoder_calls":reference_retry_calls},
            "resolvedesk":{"before":published,"after":replayed,"retry_passage_encoder_calls":current_retry_calls,
                           "retry_added_chunks":retry["added_chunks"]},
            "retrieval_sha256":hashlib.sha256((ROOT/"resolvedesk/retrieval.py").read_bytes()).hexdigest()}


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
    options=parser.parse_args()
    if options.out.exists():
        raise FileExistsError(options.out)
    result=compare(options.source)
    with options.out.open("x",encoding="utf8") as output:
        json.dump(result,output,ensure_ascii=False,indent=2)
        output.write("\n")
    print(result["reference"],result["resolvedesk"])
