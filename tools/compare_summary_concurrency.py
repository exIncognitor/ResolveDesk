"""Compare the memory context while an older summary is in flight and just after it commits."""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4


EARLY = "最初错误码是 AUTH-691"
LATE = "刚刚换了网络，仍报 AUTH-812"
TURNS = [(EARLY, "收到最初现象。")] + [(f"第 {n} 次核对终端", f"已记录第 {n} 次结果") for n in range(2, 9)]
NEW_TURN = (LATE, "已收到新错误码。")
ROOT = Path(__file__).resolve().parents[1]


class SummaryCall:
    def __init__(self, native_json):
        self.native_json = native_json
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def create(self, *, messages, **kwargs):
        prompt = messages[0]["content"]
        assert EARLY in prompt and LATE not in prompt
        self.entered.set()
        await asyncio.wait_for(self.release.wait(), 10)
        text = json.dumps({"summary": EARLY, "facts": []}, ensure_ascii=False) if self.native_json else EARLY
        return SimpleNamespace(stop_reason="end_turn", content=[{"type": "text", "text": text}])


def markers(text):
    return {"initial_error_visible": EARLY in text, "new_error_visible": LATE in text}


async def observe(call, summarize, append_turn, read_context):
    task = asyncio.create_task(summarize())
    try:
        await asyncio.wait_for(call.entered.wait(), 10)
        await append_turn()
        during = await read_context()
    finally:
        call.release.set()
        await asyncio.wait_for(task, 12)
    return {"during_generation": during, "after_snapshot_commit": await read_context()}


async def reference():
    from memory import conversation_memory as mod
    import redis.asyncio as redis

    call = SummaryCall(False)
    instance = mod.MemoryManager.__new__(mod.MemoryManager)
    instance._redis = redis.from_url(os.environ["SUMMARY_TEST_REDIS_URL"], decode_responses=True)
    instance._client = SimpleNamespace(messages=call)
    instance._model = "controlled"
    instance._get_profile = AsyncMock(return_value={})
    instance._search_episodic = AsyncMock(return_value=[])
    instance._store_episodic = AsyncMock()
    user, conv = "summary-probe-" + uuid4().hex, "conversation"
    turns = [*TURNS, NEW_TURN]
    keys = [instance._wm_key(user, conv), instance._summary_key(user, conv),
            *(instance.receipt_key(user, conv, str(i)) for i in range(len(turns)))]
    assert not await instance._redis.exists(*keys)

    async def append(index):
        message, answer = turns[index]
        await instance.commit_turn(user, conv, str(index), message, {"status": "completed", "response": answer})

    async def read():
        context = await instance.get_context(user, conv)
        return markers(context.to_prompt_text()) | {"recent_record_count": len(context.recent_messages)}

    try:
        for i in range(len(TURNS)):
            await append(i)
        data = await observe(call, lambda: instance._compress(user, conv), lambda: append(len(TURNS)), read)
        assert instance._store_episodic.await_count == 1
        return data, mod
    finally:
        await instance._redis.delete(*keys)
        await instance._redis.aclose()


async def current():
    from resolvedesk import memory as mod
    from resolvedesk.store import Principal, Store, encode

    call = SummaryCall(True)
    actor = Principal("benchmark", "employee", "employee")
    with TemporaryDirectory(prefix="summary-context-") as directory:
        store = Store(Path(directory) / "memory.sqlite3")
        try:
            memory = mod.ScopedMemory(store, None, SimpleNamespace(messages=call))
            run, _ = store.create_run(actor, TURNS[0][0], "initial")
            rid = run["id"]

            def append(turn, first=False):
                if not first:
                    store.reply(actor, rid, turn[0])
                store.claim(actor, rid)
                store.finish(actor, rid, "completed", turn[1])

            for i, turn in enumerate(TURNS):
                append(turn, first=i == 0)
            await memory.remember(actor, rid)

            async def append_new():
                append(NEW_TURN)
                await memory.remember(actor, rid)

            async def read():
                context = await memory.context(actor, rid)
                return markers(encode(context)) | {"recent_record_count": len(context["working_messages"]),
                                                   "summary_upto": context["summary_upto"]}

            data = await observe(call, memory.process_one, append_new, read)
            with store.db() as db:
                saved = db.execute("SELECT role,content FROM messages WHERE run_id=? ORDER BY seq", (rid,)).fetchall()
            assert [(r["role"], r["content"]) for r in saved] == [
                entry for message, answer in [*TURNS, NEW_TURN] for entry in (("user", message), ("assistant", answer))]
            assert data["after_snapshot_commit"]["summary_upto"] > 0
            return data, mod
        finally:
            store.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference-root", required=True, type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--side", choices=("reference", "resolvedesk"))
    args = parser.parse_args()
    if args.side:
        sys.path.insert(0, str(args.reference_root.resolve() if args.side == "reference" else ROOT))
        result, module = asyncio.run(reference() if args.side == "reference" else current())
        result["module_sha256"] = hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest()
        print(json.dumps(result))
    else:
        if not args.out or args.out.exists():
            parser.error("Choose a new output")
        sys.path.insert(0, str(ROOT))
        from resolvedesk.settings import ServiceSettings
        report = {"initial_turns": TURNS, "concurrent_turn": NEW_TURN,
                  "scope": "Same controlled summary and two evidence markers. Actual reference Redis compression "
                           "and ResolveDesk SQL worker. Only the memory fragment for the prompt is observed. "
                           "No Chroma recall, profile enrichment, final answer generation or latency measurement."}
        for side in ("reference", "resolvedesk"):
            env = os.environ.copy()
            if side == "reference":
                env["SUMMARY_TEST_REDIS_URL"] = ServiceSettings.load(ROOT).redis_url
            report[side] = json.loads(subprocess.check_output(
                [sys.executable, "-B", "-X", "utf8", __file__, "--reference-root", str(args.reference_root),
                 "--side", side], env=env, timeout=50))
        with args.out.open("x", encoding="utf-8") as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        print(json.dumps({s: report[s] for s in ("reference", "resolvedesk")}))
