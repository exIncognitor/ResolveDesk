"""Exercise the network-diagnostic HTTP path with local E5 and an in-process GGUF model."""
import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import logging
import math
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace

from fastapi.testclient import TestClient

from resolvedesk.agent import DeskAgent
from resolvedesk.app import create_app
from resolvedesk.retrieval import HybridKnowledge, LocalEmbedding
from resolvedesk.services import DeskServices
from resolvedesk.store import Principal, Store


ROOT = Path(__file__).resolve().parents[1]
EMPLOYEE = Principal("eval", "employee")
SUPPORT = Principal("eval", "reviewer", "support")


class LocalDecisionModel:
    model = "qwen2.5-local"

    def __init__(self, model_path):
        from llama_cpp import Llama
        self.llm = Llama(model_path=str(model_path), n_ctx=8192, n_threads=4, seed=19, verbose=False)
        # Cancelling an asyncio task cannot interrupt native GGUF inference.
        # Keep selection and close serialized even after a request times out.
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="gguf-eval")
        self.closed = False
        self.messages = self
        self.calls = 0

    async def create(self, *, system, messages, max_tokens, **kwargs):
        self.calls += 1
        def generate():
            return self.llm.create_chat_completion(messages=[{"role":"system","content":system}, *messages],
                temperature=0,max_tokens=max_tokens)
        result = await asyncio.get_running_loop().run_in_executor(self.executor,generate)
        choice = result["choices"][0]
        return SimpleNamespace(stop_reason="end_turn" if choice["finish_reason"]=="stop" else "max_tokens",
            content=[{"type":"text","text":choice["message"]["content"]}],usage=SimpleNamespace(**result["usage"]))

    async def close(self):
        if self.closed:
            return
        self.closed = True
        await asyncio.get_running_loop().run_in_executor(self.executor,self.llm.close)
        self.executor.shutdown(wait=True)


def evaluate(args):
    logging.disable(logging.INFO)
    fixture = ROOT / "evaluation/facet_holdout_v1.json"
    dataset = json.loads(fixture.read_text(encoding="utf8"))
    development = json.loads((ROOT/"evaluation/diagnostic_cross_chunk_v1.json").read_text(encoding="utf8"))
    sample = development["manuals"][0]
    manuals = [(m["id"], m["title"], "# "+m["title"]+"\n"+m["body"]) for m in dataset["manuals"]]
    manuals.append((sample["document_id"],sample["title"],sample["content"]))
    cases = [{"id":"qinghe-replay","doc":sample["document_id"],
        "q":"在 Windows 11 上运行青禾同步，我要留存哪个起始标识？等多久才算观察完成？",
        "facts":["批次指纹","连续三个周期均显示已对齐"]}, *dataset["cases"]]
    if args.suite == "cross-chunk":
        fixture = ROOT/"evaluation/diagnostic_cross_chunk_v1.json"
        manuals = [(m["document_id"], m["title"], m["content"]) for m in development["manuals"]]
        cases = [cases[0]] + [{"id":case["id"],"doc":next(iter(case["documents"]),None),
            "q":case["query"],"facts":case["anchors"],"missing":case["expect"]=="no_instruction"}
            for case in development["cases"]]
    model = LocalDecisionModel(args.model)
    rows = []
    with TemporaryDirectory(prefix="resolvedesk-facet-") as temp:
        store = Store(Path(temp)/"eval.sqlite")
        kb = HybridKnowledge(store,LocalEmbedding(args.embedding))
        for key,title,content in manuals:
            kb.add(SUPPORT,key,title,content,metadata=sample["metadata"])
            doc = next(d for d in kb.publications(SUPPORT) if d["document_id"]==key)
            kb.publication_action(SUPPORT,key,"publish",doc["version"],doc["revision"],"Synthetic evaluation")
        services = DeskServices(store,kb,model,mcp_configs=[])
        async def route(*args,**kwargs):
            return {"intent":"network_endpoint","fine_intent":"vpn_failure","primary":"technical",
                    "supporting":[],"entities":{},"entity_state":{}}
        services.route = route
        native_search = services.search
        async def search(p,query,top_k=5,**kwargs):
            return await native_search(p,query,top_k,**(kwargs|{"optimize":False}))
        services.search = search
        agent = DeskAgent(store,kb,model,services)
        accounts = {hashlib.sha256(b"synthetic-eval").hexdigest():vars(EMPLOYEE)}
        app = create_app(store,kb,agent,accounts)
        try:
            with TestClient(app,headers={"Authorization":"Bearer synthetic-eval"}) as client:
                for case in cases:
                    started = time.monotonic()
                    previous = model.calls
                    response = client.post("/runs",json={"message":case["q"],"request_key":"facet-eval-"+case["id"]})
                    response.raise_for_status()
                    run_id = response.json()["id"]
                    while True:
                        run = client.get("/runs/"+run_id).json()
                        if run["status"] not in {"queued","running"}: break
                        if time.monotonic()-started>105: raise TimeoutError(case["id"])
                        time.sleep(.04)
                    answer = run.get("answer") or ""
                    events = store.events(EMPLOYEE,run_id)
                    decision = next((e["payload"] for e in reversed(events) if e["kind"]=="diagnostic_retrieval"),{})
                    cites = set(re.findall(r"\[(C-[0-9a-f]{24})\]", answer))
                    excerpts = []
                    verified_spans = {}
                    valid = cites == set(decision.get("citations", []))
                    for cid in cites:
                        hit = kb.citation(EMPLOYEE,cid)
                        for span in decision.get("source_ranges",{}).get(cid,[]):
                            left,right=span["start"]-hit["start"],span["end"]-hit["start"]
                            value=hit["content"][left:right]
                            valid &= (0<=left<right<=len(hit["content"]) and value in answer and hit["document_id"]==case["doc"])
                            if valid:
                                verified_spans[cid,span["start"],span["end"]] = value
                            excerpts.append(value)
                    bindings = decision.get("facet_bindings", [])
                    bound_facts = []
                    for i,fact in enumerate(case["facts"]):
                        matches = [b for b in bindings if b["index"] == i and b["citation"] in cites]
                        bound_facts.append(any(fact in verified_spans.get((b["citation"],b["start"],b["end"]),"")
                                               for b in matches))
                    facts=[any(fact in text for text in excerpts) for fact in case["facts"]]
                    correct_state=run["status"]==("awaiting_input" if case.get("missing") else "completed")
                    rows.append({"id":case["id"],"split":"development" if case is cases[0] else "holdout",
                        "status":run["status"],"facts_covered":facts,"bound_facts":bound_facts,"citations_valid":valid,"steps":decision.get("steps",[]),
                        "passed":bool(decision) and all(facts) and valid and correct_state and (bool(case["facts"]) or not cites),
                        "calls":model.calls-previous,"latency_s":round(time.monotonic()-started,3),"answer":answer})
        finally:
            store.close()
    times=sorted(r["latency_s"] for r in rows[1:])
    with args.model.open("rb") as stream:
        model_digest = hashlib.file_digest(stream,"sha256").hexdigest()
    return {"scope":"Real ASGI /runs and polling, fixed network route, native hybrid without rewrite/rerank, local E5, CPU GGUF decisions. Synthetic texts; offsets and required facts checked against current SQL citations.",
            "suite":args.suite,"fixture_sha256":hashlib.sha256(fixture.read_bytes()).hexdigest(),"model_sha256":model_digest,
            "holdout_passed":sum(r["passed"] for r in rows[1:]),"holdout_total":len(times),
            "all_expected_bindings_verified":all(all(r["bound_facts"]) for r in rows),
            "holdout_calls":sum(r["calls"] for r in rows[1:]),"holdout_p95_s":times[math.ceil(.95*len(times))-1],
            "development_passed":rows[0]["passed"],"results":rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite",choices=("short-manuals","cross-chunk"),default="short-manuals",
                        help="Run short procedural manuals or the archived four-manual transfer suite.")
    parser.add_argument("--model",type=Path,required=True)
    parser.add_argument("--embedding",type=Path,default=ROOT/"data/models/multilingual-e5-small")
    parser.add_argument("--out",type=Path,required=True)
    args = parser.parse_args()
    report = evaluate(args)
    args.out.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf8",newline="\n")
    print(report["holdout_passed"],"/",report["holdout_total"])
