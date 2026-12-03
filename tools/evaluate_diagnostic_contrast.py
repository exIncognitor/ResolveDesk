"""Run a paired local-model comparison on the same questions and first-pass candidates."""
import argparse
import asyncio
import hashlib
import json
import math
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import httpx

from resolvedesk.diagnostic_retrieval import investigate, references, compatible, covers_error_code, SYSTEM, QUESTION_PREFIX, QUESTIONS
from resolvedesk.retrieval import HybridKnowledge, LocalEmbedding, evidence_sufficient
from resolvedesk.settings import ROOT, ServiceSettings
from resolvedesk.schema_tables import APPLICATION_TABLES
from resolvedesk.store import Store, Principal
from resolvedesk.vectors import ChromaVectors


class LocalPlanner:
    def __init__(self, http):
        self.http = http
        self.messages = self
        self.model = "qwen-local"
        self.calls = 0
        self.instructions = None
        self.first_joint = None
        self.first_call = None
        self.replays = 0

    async def create(self, *, system, messages, **options):
        self.calls += 1
        payload = options | {
            "messages":[{"role":"system","content":self.instructions or system},*messages],"seed":107,"stream":False,
        }
        first_call, self.first_call = self.first_call, None
        if first_call == "replay" and self.first_joint and self.first_joint[0] == payload:
            self.replays += 1
            return self.first_joint[1]
        res = await self.http.post("/v1/chat/completions", json=payload)
        res.raise_for_status()
        choice=res.json()["choices"][0]
        result = SimpleNamespace(content=[{"text":choice["message"]["content"]}],
                                 stop_reason="end_turn" if choice["finish_reason"]=="stop" else choice["finish_reason"])
        if first_call == "record" and system.startswith(SYSTEM):
            self.first_joint = (payload, result)
        return result


def grade(case,steps,items,answer):
    outcome=steps[-1]
    if case["expect"]=="answer":
        if case.get("distinct_evidence"):
            quotes=[]
            for item in items:
                span=item["diagnostic_span"]
                quotes.append(item["content"][span["start"]-item["start"]:span["end"]-item["start"]])
            anchors=case["anchors"]
            return (outcome=="answer" and len(items)==len(anchors)==2
                    and len({item["citation"] for item in items})==2
                    and all(item["document_id"] in case["documents"] for item in items)
                    and any(anchors[0] in quotes[i] and anchors[1] in quotes[1-i] for i in (0,1)))
        return (outcome=="answer" and items[0]["document_id"] in case["documents"]
                and any(word.casefold() in answer.casefold() for word in case["anchors"]))
    if case["expect"]=="clarify":
        field = case.get("clarify_field")
        return outcome=="clarify" and (not field or answer==QUESTION_PREFIX+QUESTIONS[field])
    return outcome in {"clarify","abstain"}


async def evaluate(args):
    if args.out.exists():
        raise FileExistsError(args.out)
    inputs=[Path(__file__),ROOT/"resolvedesk/diagnostic_retrieval.py",ROOT/"resolvedesk/retrieval.py"]
    source_hashes={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in inputs}
    casefile=args.cases
    suite=json.loads(casefile.read_bytes())
    cases=suite["cases"]
    manuals=suite.get("manuals",[])
    if args.manuals_from:
        if manuals:
            raise ValueError("Supply one synthetic manual set")
        manuals=json.loads(args.manuals_from.read_bytes())["manuals"]
    corpus=json.loads((ROOT/"knowledge/reference/catalog.json").read_bytes())["documents"]
    settings=ServiceSettings.load(ROOT)
    scope=uuid.uuid4().hex
    store=Store(settings.database_url,schema="diagnostic_"+scope)
    embedding=LocalEmbedding(ROOT/"data/models/multilingual-e5-small")
    vectors=ChromaVectors(settings.chroma_url,embedding.identity,collection="diagnostic-"+scope)
    principal=Principal("contrast","reviewer","support")
    reader=Principal("contrast","learner","employee")
    kb=HybridKnowledge(store,embedding,vectors)
    results=[]
    profiles=[("B_scope",False,False),("D_adaptive",True,True)]
    alternative = args.compare_instructions.read_text(encoding="utf8").strip() if args.compare_instructions else None
    if alternative:
        profiles=[("current",True,True),("alternative",True,True)]
    if args.compare_context:
        profiles=[("without_context",True,True),("with_context",True,True)]
    if args.compare_recalled_facets:
        profiles=[("joint_decision",True,True),("facet_decisions",True,True)]
    try:
        kb.add_many(principal,[{k:v for k,v in doc.items() if k!="path"} | {
            "content":(ROOT/doc["path"]).read_text(encoding="utf8")} for doc in corpus]+manuals)
        for doc in kb.publications(principal):
            kb.publication_action(principal,doc["document_id"],"publish",doc["version"],doc["revision"],"Isolated evaluation")
        # Bind to loopback only; the runner never reads any external model URL or API key.
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{args.port}",trust_env=False,timeout=15) as http:
            model=LocalPlanner(http)
            for i,case in enumerate(cases):
                initial=kb.search(reader,case["query"],args.top_k)
                if args.mask_initial:
                    initial=initial | {"items":[],"evidence_sufficient":False}
                rotation = i % len(profiles)
                model.first_joint = None
                for arm,(name,adaptive,extra) in enumerate(profiles[rotation:]+profiles[:rotation]):
                    if args.compare_recalled_facets:
                        model.first_call = "record" if arm == 0 else "replay"
                    model.instructions = alternative if name=="alternative" else None
                    async def search(q):
                        return await asyncio.to_thread(kb.search,reader,q,8)
                    start=time.perf_counter()
                    before=model.calls
                    replays_before=model.replays
                    status,answer,items,steps=await investigate(model,case["query"],initial,search,
                        filter_scope=True,allow_supplement=extra,adaptive=adaptive,
                        plan_recalled=name!="joint_decision",
                        read_context=(lambda cid:asyncio.to_thread(kb.citation_context,reader,cid))
                        if name=="with_context" or args.compare_recalled_facets else None)
                    elapsed=time.perf_counter()-start
                    valid=kb.validate_citations(reader,[item["citation"] for item in items])
                    def excerpt(item,span):
                        source=valid.get(item["citation"])
                        if not source or item["version"] != source["version"]:
                            return None
                        quote=source["content"][span["start"]-source["start"]:span["end"]-source["start"]]
                        if not 0 <= span["start"]-source["start"] < span["end"]-source["start"] <= len(source["content"]):
                            return None
                        return quote+" ["+item["citation"]+"]"
                    quotes=[excerpt(item,span) for item in items for span in item.get("diagnostic_spans",[item["diagnostic_span"]])]
                    verified=not items or (all(quotes) and answer=="\n\n".join(quotes))
                    eligible = [item["document_id"] for item in references(initial)
                                if compatible(case["query"]," ".join(item["publication"]["metadata"]["applicability"]))
                                and covers_error_code(case["query"],item) and initial.get("evidence_sufficient")
                                and evidence_sufficient(case["query"],[item])]
                    results.append({"id":case["id"],"policy":name,"status":status,"steps":steps,
                        "initial_ranked_documents":[item["document_id"] for item in initial["items"]],
                        "initial_answer_eligible_documents":eligible,
                        "answer":answer,"documents":[item["document_id"] for item in items],
                        "verified_citations":len(items) if verified else 0,"model_calls":model.calls-before,
                        "replayed_first_decision":model.replays>replays_before,
                        "physical_model_calls":model.calls-before-(model.replays-replays_before),
                        "initial_citations":[i["citation"] for i in initial["items"]],
                        "delivered_citations":[i["citation"] for i in items],
                        "elapsed_seconds":round(elapsed,3),"passed":verified and grade(case,steps,items,answer)})
                print(case["id"],[row["steps"] for row in results[-len(profiles):]],flush=True)
    finally:
        try:
            schema="diagnostic_"+scope
            collection="diagnostic-"+scope
            if store.database.schema!=schema or vectors.name!=collection:
                raise RuntimeError("Unexpected evaluation resource")
            current=vectors.request("GET",vectors.base+"/"+collection)
            if current["id"]!=vectors.path.rsplit("/",1)[-1]:
                raise RuntimeError("Evaluation collection identity changed")
            with store.db(write=True) as db:
                tables={row[0] for row in db.execute("SELECT tablename FROM pg_tables WHERE schemaname=?",(schema,))}
                if not tables or not tables<=APPLICATION_TABLES:
                    raise RuntimeError("Unexpected evaluation schema contents")
                for table in sorted(tables):
                    db.execute(f'DROP TABLE "{schema}"."{table}"')
                db.execute(f'DROP SCHEMA "{schema}"')
            vectors.request("DELETE",vectors.base+"/"+collection)
        finally:
            vectors.close()
            store.close()
    if any(hashlib.sha256(p.read_bytes()).hexdigest()!=source_hashes[p.name] for p in inputs):
        raise ValueError("Evaluator or implementation changed during comparison")
    report={"model":"Qwen2.5-1.5B-Instruct-GGUF Q4_K_M","model_revision":"91cad51170dc346986eccefdc2dd33a9da36ead9",
            "decision_source_sha256":source_hashes["diagnostic_retrieval.py"],"source_hashes":source_hashes,
            "embedding":embedding.identity,"controlled_generation":False,"api_cost":0,
            "corpus_documents":len(corpus)+len(manuals), "initial_top_k":args.top_k,
            "manuals_sha256":hashlib.sha256(json.dumps(manuals,sort_keys=True).encode()).hexdigest(),
            "initial_candidates_deliberately_masked":args.mask_initial,
            "case_sha256":hashlib.sha256(casefile.read_bytes()).hexdigest(),"results":results,
            "scope":"Initial read is native hybrid; local generator performs evidence decision. Stage evaluation, not production chat quality. Invalid decisions are failures even on unsupported cases.",
            "scores":{name:sum(row["passed"] for row in results if row["policy"]==name) for name,_,_ in profiles}}
    if alternative:
        report["paired_instructions"]={"current":SYSTEM,"alternative":alternative}
    if args.compare_recalled_facets:
        report["paired_decisions"]="Within each question, reuse the first real joint response when the entire request matches. Further decisions run locally. Per-arm latency includes replay and cannot compare deployment latency."
    for name,_,_ in profiles:
        rows=[row for row in results if row["policy"]==name]
        times=sorted(row["elapsed_seconds"] for row in rows)
        report.setdefault("metrics",{})[name]={
            "decision_p95_seconds":times[math.ceil(.95*len(times))-1],
            "model_calls":sum(r["model_calls"] for r in rows),
            "searches":sum("search" in r["steps"] for r in rows),
            "context_reads":sum("read_context" in r["steps"] for r in rows),
            "verified_citations":sum(r["verified_citations"] for r in rows),
            "by_expected_action":{label:sum(r["passed"] for r in rows if r["id"] in
                {c["id"] for c in cases if c["expect"]==label}) for label in ("answer","clarify","no_instruction")}}
    with args.out.open("x",encoding="utf8") as f:
        json.dump(report,f,ensure_ascii=False,indent=2)
        f.write("\n")
    print(report["scores"])


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port",type=int,required=True)
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--cases",type=Path,default=ROOT/"evaluation/diagnostic_contrast_v1.json")
    parser.add_argument("--mask-initial",action="store_true",help="Fault injection: hide first-pass evidence only")
    modes=parser.add_mutually_exclusive_group()
    modes.add_argument("--compare-instructions",type=Path,help="Compare two prompts using the same adaptive policy")
    modes.add_argument("--compare-context",action="store_true",help="Compare access to one pinned source window")
    modes.add_argument("--compare-recalled-facets",action="store_true",help="Compare joint and per-question decisions on identical recalled neighbors")
    parser.add_argument("--top-k",type=int,choices=range(1,21),default=5)
    parser.add_argument("--manuals-from",type=Path,help="Reuse the synthetic manuals of a prior suite")
    asyncio.run(evaluate(parser.parse_args()))
