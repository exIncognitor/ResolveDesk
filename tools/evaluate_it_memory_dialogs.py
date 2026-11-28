"""Score source-bound employee OS memory turn by turn using the real SQL-backed memory worker."""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from resolvedesk.memory import ScopedMemory
from resolvedesk.store import Principal, Store

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "evaluation/it_memory_dialogs_v1.json"


async def evaluate(root):
    data = json.loads(FIXTURE.read_bytes())
    results = []
    actors = {"a": Principal("one", "sam"), "b": Principal("one", "jo"), "x": Principal("two", "sam")}
    for index, case in enumerate(data["cases"]):
        store = Store(root / f"memory-{index}.db")
        try:
            memory = ScopedMemory(store, None, None)
            steps = []
            for turn, item in enumerate(case["turns"], 1):
                person = actors[item["actor"]]
                run, _ = store.create_run(person, item["user"], f"case-{index}-turn-{turn}")
                store.claim(person, run["id"])
                store.finish(person, run["id"], "completed", "已记录。")
                await memory.remember(person, run["id"])
                while await memory.process_one():
                    pass
                actual = (await memory.context(person, run["id"]))["profile"].get("os")
                steps.append({"turn": turn, "actual": actual, "expected": item["os"], "passed": actual == item["os"]})
            results.append({"name": case["name"], "passed": all(s["passed"] for s in steps), "turns": steps})
        finally:
            store.close()
    steps = [s for case in results for s in case["turns"]]
    return dict(scope="Isolated SQLite per dialogue. Actual store, memory maintenance and context assembly. Fixed assistant reply, no chat model or embeddings. Measures current OS only.",
                fixture_sha256=hashlib.sha256(FIXTURE.read_bytes()).hexdigest(), dialogs=len(results),
                passed_dialogs=sum(case["passed"] for case in results), turns=len(steps),
                passed_turns=sum(s["passed"] for s in steps), cases=results)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    dest = parser.parse_args().output
    if dest.exists():
        parser.error("Choose a new report path")
    with TemporaryDirectory(prefix="resolvedesk-os-eval-") as tmp:
        report = asyncio.run(evaluate(Path(tmp)))
    with dest.open("x", encoding="utf8") as out:
        json.dump(report, out, ensure_ascii=False, indent=2)
        out.write("\n")
    print({k: report[k] for k in ("dialogs", "passed_dialogs", "turns", "passed_turns")})


if __name__ == "__main__":
    main()
