"""Replay one transient model failure at t=0 and identical requests at 1, 4 and 5 seconds."""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock


async def observe(kind, source):
    # Resolve each project's own imports in a fresh process.
    sys.path.insert(0, str(source))
    if kind == "reference":
        from core import intent_recognizer as module
        recognizer = module.IntentRecognizer(api_key="offline-fixture")
        recognizer._embedding_enabled = False
        await recognizer.client.close()
        payload = {"intent": "technical_login", "confidence": 0.96, "reasoning": "controlled recovery"}
    else:
        from resolvedesk import intent as module
        recognizer = module.ITIntentRecognizer(None)
        payload = {"fine_intents": ["account_unlock"], "confidence": 0.96, "urgency": 1}
    reply = SimpleNamespace(stop_reason="end_turn", content=[{"type": "text", "text": json.dumps(payload)}])
    model = AsyncMock(side_effect=[TimeoutError("controlled initial failure"), reply])
    recognizer.client = SimpleNamespace(messages=SimpleNamespace(create=model))
    rows = []
    for elapsed in (0, 1, 4, 5):
        module.time = SimpleNamespace(monotonic=lambda: elapsed)
        result = await recognizer.recognize("上次的操作又卡住了")
        rows.append({"elapsed_s": elapsed, "model_attempts": model.await_count,
                     "label": result.intent.value if kind == "reference" else result.fine_intent,
                     "confidence": result.confidence})
    return {"source_sha256": hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest(), "rows": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--observe", choices=("reference", "resolvedesk"))
    args = parser.parse_args()
    if args.observe:
        root = args.reference.resolve() if args.observe == "reference" else Path(__file__).resolve().parents[1]
        print(json.dumps(asyncio.run(observe(args.observe, root))))
    else:
        if not args.out or args.out.exists():
            parser.error("Choose a new output file with --out")
        report = {"scope": "Same message, fresh process, vector unconfigured, one injected model failure then success. Measures cache recovery only; labels differ by domain."}
        for kind in ("reference", "resolvedesk"):
            result = subprocess.check_output([sys.executable, "-X", "utf8", "-B", __file__, "--reference",
                                              str(args.reference.resolve()), "--observe", kind])
            report[kind] = json.loads(result)
        with args.out.open("x", encoding="utf-8") as out:
            json.dump(report, out, ensure_ascii=False, indent=2)
            out.write("\n")
