"""Compare the data returned to the caller when a knowledge lookup fails."""
import argparse
import ast
import asyncio
import hashlib
import importlib.util
import json
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, Optional
from unittest.mock import AsyncMock, patch

import chromadb
from resolvedesk.reliable_retrieval import ReliableRetrieval
from resolvedesk.retrieval import HybridKnowledge, LocalEmbedding
from resolvedesk.settings import ROOT
from resolvedesk.store import Principal, Store
from tooling.tool_manager import MCPToolManager
from tools.compare_reference_retrieval import MatchedEncoder


QUERY = "VPN 连接超时如何核对客户端状态"
TITLE = "VPN 客户端状态核对"
CONTENT = "VPN 连接超时时，先记录客户端的连接状态和错误提示，再向服务台反馈。"


def reference_functions(root):
    manager_file = root / "tooling/tool_manager.py"
    app_file = root / "api/main.py"
    spec = importlib.util.spec_from_file_location("reference_outage_manager", manager_file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # The actual nested fallback is self-contained. Loading the entire reference
    # application would start unrelated services and model clients.
    tree = ast.parse(app_file.read_text(encoding="utf-8-sig"))
    callback, = (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "knowledge_fallback")
    symbols = {"Dict": Dict, "Any": Any, "Optional": Optional}
    exec(compile(ast.Module(body=[callback], type_ignores=[]), str(app_file), "exec"), symbols)
    return module, symbols["knowledge_fallback"]


async def reference_lookup(module, fallback, kb, failed):
    manager = module.MCPToolManager(api_key="offline-placeholder")
    manager.rewrite_query = AsyncMock(return_value=[QUERY])
    async def lookup(params, context):
        if failed:
            raise ConnectionError("simulated unavailable index")
        return await kb.search_handler(params, context)
    manager.register(module.Tool("knowledge_search", "fixture", lookup, {"type": "object"}, fallback=fallback))
    try:
        result = await manager.search_with_rewrite("knowledge_search", QUERY, 5)
        return {"success": result.success, "rows": len(result.data),
                "fallback_rows": sum(row.get("fallback") is True for row in result.data),
                "rows_with_reference_text": sum(row.get("content")==CONTENT for row in result.data)}
    finally:
        await manager._client.close()


async def current_lookup(kb, reader, failure):
    manager = MCPToolManager(api_key="offline-placeholder")
    pipeline = ReliableRetrieval(kb, None, manager)
    normal = kb.search
    def with_fault(principal, query, top_k, mode):
        if failure == "all" or (failure == "semantic" and mode != "bm25"):
            raise ConnectionError("simulated unavailable index")
        return normal(principal, query, top_k, mode)
    try:
        with patch.object(kb, "search", side_effect=with_fault):
            result = await pipeline.search(reader, QUERY, optimize=False)
        citations = [row["citation"] for row in result["items"]]
        verified = kb.validate_citations(reader, citations)
        return {"degraded": result["degraded"], "effective_mode": result["effective_mode"],
                "rows": len(citations), "evidence_sufficient": result["evidence_sufficient"],
                "authorized_reference_rows": sum(row["content"] == CONTENT for row in verified.values())}
    finally:
        await manager._client.close()


async def compare(root):
    module, fallback = reference_functions(root)
    spec = importlib.util.spec_from_file_location("reference_outage_knowledge", root/"tooling/knowledge_base.py")
    source = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(source)
    encoder = LocalEmbedding(ROOT/"data/models/multilingual-e5-small")
    staff, reader = Principal("lab","reviewer","support"), Principal("lab","employee","employee")
    client = chromadb.EphemeralClient(settings=chromadb.Settings(anonymized_telemetry=False))
    name = "outage-" + uuid.uuid4().hex
    with tempfile.TemporaryDirectory(prefix="rd-outage-comparison-") as tmp:
        store = Store(Path(tmp)/"isolated.sqlite3")
        collection = client.create_collection(name, embedding_function=MatchedEncoder(encoder))
        try:
            ref = source.KnowledgeBase.__new__(source.KnowledgeBase)
            ref._collection, ref._write_lock = collection, threading.RLock()
            ref.add_documents([{"title":TITLE,"content":CONTENT,"document_id":"vpn-reference"}])
            kb = HybridKnowledge(store, encoder)
            entry = kb.add(staff,"vpn-reference",TITLE,CONTENT,metadata={
                "material_type":"technical_reference","applicability":["VPN client"],"domains":["network_endpoint"],
                "source_urls":["https://example.org/training"],"source_checked_on":"2026-11-27",
                "effective_from":1,"expires_at":4102444700})
            kb.publication_action(staff,"vpn-reference","publish",entry["version"],1,"Synthetic test review")
            results = {}
            for condition in ("healthy", "semantic", "all"):
                results[condition] = {
                    "reference": await reference_lookup(module, fallback, ref, condition != "healthy"),
                    "resolvedesk": await current_lookup(kb, reader, condition)}
        finally:
            client.delete_collection(name)
            store.close()
    return {"conditions":results, "query":QUERY,"paid_calls":0,
            "scope":"Injected lookup failures. Same document and local E5, one fixed query, no model rewrite. Reference uses the original manager, native search and application fallback over ephemeral Chroma. Current uses ReliableRetrieval with isolated SQLite, offline vectors and real lexical fallback. This checks returned evidence, not answer quality or latency.",
            "reference_sha256":{p:hashlib.sha256((root/p).read_bytes()).hexdigest() for p in ("tooling/tool_manager.py","tooling/knowledge_base.py","api/main.py")}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference-root", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists():
        raise FileExistsError(args.out)
    report = asyncio.run(compare(args.reference_root))
    with args.out.open("x",encoding="utf-8") as out:
        json.dump(report,out,ensure_ascii=False,indent=2)
        out.write("\n")
    print(json.dumps(report["conditions"],ensure_ascii=False))
