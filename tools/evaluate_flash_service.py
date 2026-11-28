"""Opt-in live Flash generation and judging through the application's isolated ASGI quality runner."""
import argparse
import asyncio
import hashlib
import json
import logging
import os
from pathlib import Path
from urllib.parse import urlsplit
import uuid

from dotenv import dotenv_values

from core.model_client import ModelClient
from resolvedesk.coordination import Coordination
from resolvedesk.eval_models import EvalDataset
from resolvedesk.quality import QualityRunner
from resolvedesk.retrieval import HybridKnowledge, LocalEmbedding
from resolvedesk.settings import ROOT, ServiceSettings
from resolvedesk.store import Principal, Store
from resolvedesk.vectors import ChromaVectors


def fixtures():
    catalog = json.loads((ROOT / "knowledge/reference/catalog.json").read_bytes())
    docs = []
    for spec in catalog["documents"]:
        fields = {k: v for k, v in spec.items() if k != "path"}
        docs.append(dict(fields, content=(ROOT / spec["path"]).read_text(encoding="utf8")))
    domains = {"access": "account_access", "permissions": "account_access", "devices": "device_service",
               "endpoint": "network_endpoint", "vpn": "network_endpoint"}
    for path in sorted((ROOT / "knowledge").glob("*.md")):
        content = path.read_text(encoding="utf8")
        metadata = dict(material_type="simulated_policy", applicability=["模拟 IT 服务台"],
                        domains=[domains.get(path.stem, "software_license")], source_urls=[],
                        source_checked_on="2026-10-27", effective_from=1793059200, expires_at=1800835200)
        docs.append(dict(document_id=path.stem, title=content.splitlines()[0].lstrip("# "), content=content,
                         visibility="tenant", metadata=metadata))
    return docs


def flash(runtime_root=ROOT):
    config = dotenv_values(runtime_root / ".env")
    key = config.get("DEEPSEEK_API_KEY")
    if not key and urlsplit(config.get("ANTHROPIC_BASE_URL") or "").hostname == "api.deepseek.com":
        key = config.get("ANTHROPIC_API_KEY")
    if not key:
        raise ValueError("Set DEEPSEEK_API_KEY in .env or configure the legacy key with its DeepSeek base URL")
    return ModelClient(api_key=key, protocol="anthropic", base_url="https://api.deepseek.com/anthropic",
                       model="deepseek-flash", timeout=45)


async def evaluate(args):
    dataset = EvalDataset.model_validate_json(args.dataset.read_bytes()).model_dump()
    settings = ServiceSettings.load(args.runtime_root)
    identity = "judge_" + uuid.uuid4().hex
    store = Store(settings.database_url, schema=identity)
    model = LocalEmbedding(args.runtime_root / "data/models/multilingual-e5-small")
    vectors = ChromaVectors(settings.chroma_url, model.identity, collection=identity.replace("_", "-"))
    coord = Coordination(settings.redis_url, identity)
    client = flash(args.runtime_root)
    try:
        kb = HybridKnowledge(store, model, vectors)
        reviewer = Principal("demo", "support", "support")
        docs = fixtures()
        for pos in range(0, len(docs), 8):
            kb.add_many(reviewer, docs[pos:pos + 8])
        for doc in kb.publications(reviewer):
            kb.publication_action(reviewer, doc["document_id"], "publish", doc["version"], doc["revision"],
                                  "Reviewed synthetic evaluation fixture")
        runner = QualityRunner(store, kb, lambda: client, coordination=coord)
        report = await runner.run(reviewer, identity, len(dataset["dialog_cases"]), True,
                                  lambda done, total: print(f"{done}/{total}", flush=True), dataset=dataset)
        return dict(model=client.model, same_model_judge=True, dataset=args.dataset.name,
                    dataset_sha256=hashlib.sha256(args.dataset.read_bytes()).hexdigest(),
                    fixture_documents=len(docs), fixture_sha256={d["document_id"]:hashlib.sha256(d["content"].encode()).hexdigest() for d in docs},
                    usage=client.usage_summary(), result=report)
    finally:
        await client.close()
        await coord.close()
        vectors.close()
        store.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--runtime-root", type=Path, default=ROOT,
                        help="Read credentials, local service addresses and E5 weights from this installation")
    parser.add_argument("--live", action="store_true", required=True, help="Send synthetic evaluation turns to DeepSeek")
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Choose a fresh report path")
    os.environ["RESOLVEDESK_EXECUTION_POLICY"] = "full"
    os.environ["RESOLVEDESK_RETRIEVAL_POLICY"] = "always"
    logging.disable(logging.INFO)
    result = asyncio.run(evaluate(args))
    with args.output.open("x", encoding="utf8", newline="\n") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
        f.write("\n")
