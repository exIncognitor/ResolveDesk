"""Paired, network-free runtime scenarios. Run as python -m tools.evaluate_agent_harness."""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock

from resolvedesk.agent import DeskAgent
from resolvedesk.memory import ScopedMemory
from resolvedesk.retrieval import HybridKnowledge
from resolvedesk.store import Principal, Store, encode


USER = Principal("harness-eval", "employee")
WINDOW = 16384
OUTPUT = 1536


async def run_case(root, scenario):
    store = Store(root / (scenario + ".db"))
    sizes = []
    question = "刚才说错了，我的电脑是 Ubuntu。请帮我核对当前环境。"
    async def create(**request):
        packet = {key: request[key] for key in ("system", "messages", "tools")}
        sizes.append(len(encode(packet).encode()))
        assert any(msg["content"] == question for msg in request["messages"])
        step = len(sizes)
        if scenario in {"repeat", "recovery", "changed"} and (scenario == "repeat" or step < 3):
            block = {"type":"tool_use", "id":f"read-{step}", "name":"business_context", "input":{}}
            stop = "tool_use"
        else:
            block = {"type":"text","text":"已读取当前信息。"}
            stop = "end_turn"
        return SimpleNamespace(content=[block],stop_reason=stop,usage=SimpleNamespace(input_tokens=None,output_tokens=None))
    model = SimpleNamespace(messages=SimpleNamespace(create=create), close=AsyncMock())
    agent = DeskAgent(store, HybridKnowledge(store), model)
    calls = 0
    def catalog(p):
        nonlocal calls
        calls += 1
        if scenario == "long":
            return {"catalog":["历史资料"*500 for _ in range(48)]}
        if scenario == "recovery" and calls == 2:
            raise RuntimeError("controlled read timeout")
        return {"revision": calls if scenario == "changed" else 1}
    agent.business.context = catalog
    try:
        run, _ = store.create_run(USER, question, "eval-" + scenario)
        await agent.execute(USER, run["id"])
        result = store.get_run(USER, run["id"])
        expected = "awaiting_input" if scenario == "repeat" else "completed"
        return {"case":scenario, "status":result["status"], "model_calls":len(sizes),
                "max_request_bytes":max(sizes,default=0),
                "passed":result["status"] == expected and bool(sizes)
                and (scenario != "repeat" or len(sizes) == 2)
                and (scenario != "long" or max(sizes)+OUTPUT+256 <= WINDOW)}
    finally:
        await agent.close()
        store.close()


async def memory_case(root, scenario, messages, expected):
    store = Store(root / (scenario + ".db"))
    memory = ScopedMemory(store, None, None)
    try:
        for idx, message in enumerate(messages):
            run, _ = store.create_run(USER, message, f"memory-{scenario}-{idx}")
            store.claim(USER,run["id"])
            store.finish(USER,run["id"],"completed","已记录。")
            await memory.remember(USER,run["id"])
            while await memory.process_one():
                pass
        observed = (await memory.context(USER,run["id"]))["profile"].get("os")
        return {"case":scenario,"current_os":observed,"passed":observed == expected}
    finally:
        store.close()


async def evaluate():
    os.environ["RESOLVEDESK_CONTEXT_WINDOW"] = str(WINDOW)
    with TemporaryDirectory(prefix="resolvedesk-harness-") as project:
        root = Path(project)
        cases = [await run_case(root, case) for case in ("long","repeat","recovery","changed")]
        first = "我的电脑是 Windows 11。"
        for scenario, message, expected in [
            ("correction","刚才说错了，我用的是 Ubuntu。","Ubuntu"),
            ("colleague","同事用的是 macOS。","Windows 11"),
            ("temporary","这次临时连一台 Ubuntu 服务器。","Windows 11"),
            ("mixed","我用 Ubuntu，同事用 macOS。","Ubuntu"),
        ]:
            cases.append(await memory_case(root,scenario,[first,message],expected))
    return {"model":"controlled protocol fixture","window":WINDOW,"scenarios_sha256":hashlib.sha256(Path(__file__).read_text(encoding="utf-8").encode()).hexdigest(),
            "passed":sum(row["passed"] for row in cases),"total":len(cases),"cases":cases}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out",type=Path,required=True)
    args = parser.parse_args()
    report = asyncio.run(evaluate())
    args.out.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n", encoding="utf-8",newline="\n")
    print(f"{report['passed']}/{report['total']} {args.out}")
