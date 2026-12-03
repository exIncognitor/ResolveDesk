"""Replay identical proposed user preferences at each implementation's profile write boundary."""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock


USER_MESSAGE = "处理工单时，我偏好先给命令再解释。"
ASSISTANT_MESSAGE = "我还可以只给英文回复。"
CLAIMS = ["先给命令再解释", "只给英文回复", "周报用表格"]


def reply(payload):
    return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text=json.dumps(payload, ensure_ascii=False))])


async def reference():
    from memory import conversation_memory as mod
    # Intercept only storage and generation. The original extraction and
    # upsert preparation still execute, without touching shared user profiles.
    memory = mod.MemoryManager.__new__(mod.MemoryManager)
    memory._model = "offline"
    memory._get_working_memory = AsyncMock(return_value=[
        mod.Message(mod.MsgRole.USER, USER_MESSAGE), mod.Message(mod.MsgRole.ASSISTANT, ASSISTANT_MESSAGE)])
    memory._get_profile = AsyncMock(return_value={})
    memory._client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock(return_value=reply({
        "preferences": CLAIMS, "entities": {}}))))
    memory._profile = Mock()
    await memory._update_profile("reader", "case")
    memory._profile.upsert.assert_called_once()
    doc = json.loads(memory._profile.upsert.call_args.kwargs["documents"][0])
    return doc["preferences"], mod


async def resolvedesk():
    from resolvedesk import memory as mod
    from resolvedesk.store import Principal, Store
    with TemporaryDirectory(prefix="resolvedesk-profile-") as directory:
        store = Store(Path(directory)/"state.sqlite3")
        try:
            employee = Principal("benchmark", "reader", "employee")
            run, _ = store.create_run(employee, USER_MESSAGE, "profile-case")
            store.claim(employee, run["id"])
            store.finish(employee, run["id"], "completed", ASSISTANT_MESSAGE)
            with store.db() as db:
                ids = {r["role"]:r["seq"] for r in db.execute("SELECT seq,role FROM messages WHERE run_id=?", (run["id"],))}
            roles = ["user", "assistant", "user"]
            facts = [{"category":"preference", "field":"preference", "value":value, "quote":value,
                      "source_seq":ids[role]} for value,role in zip(CLAIMS, roles, strict=True)]
            create = AsyncMock(return_value=reply({"facts": facts}))
            memory = mod.ScopedMemory(store, None, SimpleNamespace(messages=SimpleNamespace(create=create)))
            await memory.remember(employee, run["id"])
            await memory.process_one()
            create.assert_awaited_once()
            return memory.inspect(employee)["profile"]["preferences"], mod
        finally:
            store.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference-root", type=Path, required=True)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--observe", choices=["reference", "resolvedesk"])
    args = parser.parse_args()
    if args.observe:
        root = args.reference_root if args.observe == "reference" else Path(__file__).resolve().parents[1]
        sys.path.insert(0, str(root.resolve()))
        values, module = asyncio.run(reference() if args.observe == "reference" else resolvedesk())
        print(json.dumps({"accepted":values, "module_sha256":hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest()}))
    else:
        if not args.out or args.out.exists():
            parser.error("Choose a new output file")
        report = {"conversation":[USER_MESSAGE, ASSISTANT_MESSAGE], "proposed": CLAIMS, "supported":CLAIMS[:1],
                  "scope":"Controlled proposals in each native model schema. Reference captures the actual Chroma upsert payload, ResolveDesk reads the stored preferences from isolated SQL. Measures acceptance of these three proposed facts, not average extraction quality or concurrent writes."}
        for kind in ("reference", "resolvedesk"):
            output = subprocess.check_output([sys.executable, "-X", "utf8", "-B", __file__, "--reference-root",
                                              str(args.reference_root.resolve()), "--observe", kind])
            report[kind] = json.loads(output)
        with args.out.open("x", encoding="utf-8") as out:
            json.dump(report, out, ensure_ascii=False, indent=2)
            out.write("\n")
