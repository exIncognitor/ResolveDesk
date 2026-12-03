"""Opt-in, isolated DeepSeek Flash evaluations. Inputs and scoring are frozen before scoring."""
import argparse
import asyncio
from copy import deepcopy
import hashlib
import json
import logging
import os
from pathlib import Path
import time
import uuid

from core.model_client import ModelClient
from resolvedesk.diagnostic_retrieval import investigate
from resolvedesk.eval_models import EvalDataset
from resolvedesk.quality import QualityRunner
from resolvedesk.retrieval import HybridKnowledge, LocalEmbedding
from resolvedesk.settings import ROOT
from resolvedesk.store import Principal, Store
from tools.evaluate_diagnostic_contrast import grade
from tools.evaluate_flash_service import fixtures


MODEL = "deepseek-v4.1-flash-free"
ENDPOINT = "https://100milionseek.top/v1"
OFFICIAL_MODEL = "deepseek-flash"
OFFICIAL_ENDPOINT = "https://api.deepseek.com/anthropic"
RAG = ("diagnostic_contrast_v1", "diagnostic_transfer_v1", "diagnostic_paragraph_holdout",
       "diagnostic_cross_chunk_transfer", "diagnostic_flash_dec03_v1")
BUSINESS = ("iteration4_live_holdout", "flash_service_boundaries_v1", "flash_paired_transfer_v1",
            "service_four_turn_transfer_v1", "conflict_fact_transfer_v1", "service_e2e_dec03_v1")
READER = Principal("demo", "learner", "employee")
SUPPORT = Principal("demo", "support", "support")


def dataset(name):
    return json.loads((ROOT / "evaluation" / (name + ".json")).read_bytes())


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def save(path, obj):
    with path.open("x", encoding="utf8") as fp:
        json.dump(obj, fp, ensure_ascii=False, indent=2)
        fp.write("\n")


def client(provider):
    keys = [line.strip() for line in (ROOT / "key.txt").read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    if provider == "official":
        if not keys or not keys[0].startswith("sk-") or any(c.isspace() for c in keys[0]):
            raise ValueError("Expected official DeepSeek credential in slot one")
        return ModelClient(protocol="anthropic", base_url=OFFICIAL_ENDPOINT, api_key=keys[0], model=OFFICIAL_MODEL, timeout=45)
    if provider != "free" or len(keys) < 2 or any(c.isspace() for c in keys[1]):
        raise ValueError("Expected the free gateway credential in slot two")
    return ModelClient(protocol="openai", base_url=ENDPOINT, api_key=keys[1], model=MODEL, timeout=45)


def suite(mode):
    jobs = []
    names = RAG if mode == "rag" else BUSINESS
    for name in names:
        data = dataset(name)
        rows = data["cases"] if mode == "rag" else EvalDataset.model_validate(data).model_dump()["dialog_cases"]
        for row in rows:
            jobs.append((name, row, "natural"))
            # Additional failover probe on prespecified supported topics; kept out of natural results.
            if mode == "rag" and name == "diagnostic_flash_dec03_v1" and row["expect"] == "answer":
                jobs.append((name, row, "masked"))
    return jobs


def validated_quotes(kb, answer, items):
    sources = kb.validate_citations(READER, [i["citation"] for i in items])
    snippets = []
    for item in items:
        current = sources.get(item["citation"])
        if not current or current["version"] != item["version"]:
            return False
        for span in item.get("diagnostic_spans", [item["diagnostic_span"]]):
            a, b = span["start"] - current["start"], span["end"] - current["start"]
            if not 0 <= a < b <= len(current["content"]):
                return False
            snippets.append(current["content"][a:b] + " [" + item["citation"] + "]")
    return bool(items) and answer == "\n\n".join(snippets)


async def rag_pair(kb, case, condition, index, provider):
    query = case["query"]
    initial = await asyncio.to_thread(kb.search, READER, query, 8)
    if initial.get("degraded"):
        raise RuntimeError("Initial search degraded")
    if condition == "masked":
        initial = dict(initial, items=[], evidence_sufficient=False)
    arms = []
    for adaptive in ([False, True] if index % 2 == 0 else [True, False]):
        planner = client(provider)
        observations = []
        async def search(q):
            value = await asyncio.to_thread(kb.search, READER, q, 8)
            observations.append({"search": q, "degraded": value.get("degraded")})
            return value
        async def read(cid):
            observations.append({"read_context": cid})
            return await asyncio.to_thread(kb.citation_context, READER, cid)
        start = time.monotonic()
        row = {"arm": "adaptive" if adaptive else "single"}
        try:
            status, answer, items, steps = await investigate(planner, query, deepcopy(initial), search,
                adaptive=adaptive, allow_supplement=adaptive, read_context=read if adaptive else None)
            verified = validated_quotes(kb, answer, items) if items else False
            valid_answer = steps[-1] != "answer" or verified
            row.update(status=status, answer=answer, steps=steps, verified=verified,
                       documents=[i["document_id"] for i in items],
                       passed=valid_answer and "invalid_decision" not in steps and grade(case, steps, items, answer))
        except Exception as exc:
            row.update(error=type(exc).__name__, passed=False)
        finally:
            row.update(usage=planner.usage_summary(), observations=observations, seconds=round(time.monotonic()-start, 3))
            await planner.close()
        arms.append(row)
    return {"condition": condition, "expect": case["expect"], "gold_documents":case["documents"],
            "initial_documents":[i["document_id"] for i in initial["items"]], "arms":arms}


async def e2e(store, kb, name, case, provider):
    model = client(provider)
    data = dataset(name)
    single = {"version":data["version"], "title":data["title"], "provenance":data["provenance"],
              "assets":data.get("assets", []), "dialog_cases":[case]}
    try:
        summary = await QualityRunner(store, kb, lambda:model).run(
            SUPPORT, uuid.uuid4().hex, 1, True, lambda *_:None, dataset=single)
        return {"result":summary["results"][0], "valid_total":summary["valid_total"],
                "evaluation_errors":summary["evaluation_errors"], "usage":model.usage_summary()}
    finally:
        await model.close()


async def main(args):
    jobs = suite(args.mode)
    folder = args.output
    folder.mkdir(exist_ok=False, parents=True)
    documents = fixtures()
    if args.mode == "rag":
        documents += dataset("diagnostic_cross_chunk_v1")["manuals"]
    scratch = ROOT / ".codex-runtime" / ("flash-comparison-" + uuid.uuid4().hex)
    scratch.mkdir()
    sources = {f.relative_to(ROOT).as_posix():hashlib.sha256(f.read_bytes()).hexdigest()
               for folder_name in ("resolvedesk", "agents", "core", "tooling")
               for f in (ROOT/folder_name).glob("*.py")}
    files = {name:digest(dataset(name)) for name in (RAG if args.mode=="rag" else BUSINESS)}
    official = args.provider == "official"
    save(folder/"manifest.json", {"model_requested":OFFICIAL_MODEL if official else MODEL,
        "endpoint":OFFICIAL_ENDPOINT if official else ENDPOINT, "mode":args.mode,
        "backend":"SQLite; exact local E5 vectors and BM25", "same_model_judge":args.mode=="e2e",
        "documents":len(documents),"documents_sha256":digest(documents),"inputs":files,"engine":sources,
        "evaluator_sha256":hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "units":[[n,c["id"],cond] for n,c,cond in jobs]})
    store = Store(scratch / "fixtures.sqlite3")
    try:
        kb = HybridKnowledge(store, LocalEmbedding(ROOT/"data/models/multilingual-e5-small"))
        for pos in range(0,len(documents),8):
            kb.add_many(SUPPORT,documents[pos:pos+8])
        for doc in kb.publications(SUPPORT):
            kb.publication_action(SUPPORT,doc["document_id"],"publish",doc["version"],doc["revision"],"Synthetic evaluation fixture")
        limit = asyncio.Semaphore(args.workers)
        async def run(index, job):
            name, case, condition = job
            async with limit:
                try:
                    result = (await rag_pair(kb,case,condition,index,args.provider) if args.mode=="rag" else
                              await e2e(store,kb,name,case,args.provider))
                except Exception as exc:
                    result = {"error":type(exc).__name__}
                save(folder/f"{index:03}.json", {"suite":name, "id":case["id"], "condition":condition, **result})
                print(args.mode,index,case["id"],result.get("error","saved"),flush=True)
        await asyncio.gather(*(run(i,j) for i,j in enumerate(jobs)))
    finally:
        store.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=("rag","e2e"))
    p.add_argument("--live",action="store_true",required=True)
    p.add_argument("--provider",choices=("official","free"),required=True)
    p.add_argument("--output",required=True,type=Path)
    p.add_argument("--workers",type=int,default=2,choices=range(1,7))
    args = p.parse_args()
    os.environ["RESOLVEDESK_EXECUTION_POLICY"]="full"
    os.environ["RESOLVEDESK_RETRIEVAL_POLICY"]="always"
    logging.disable(logging.INFO)
    asyncio.run(main(args))
