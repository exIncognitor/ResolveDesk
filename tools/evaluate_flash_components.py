"""Live three-channel intent replay and blinded pointwise Judge controls."""
import argparse
import asyncio
from dataclasses import asdict
import hashlib
import json
from pathlib import Path

from evaluation.evaluator import LLMJudge
from resolvedesk.eval_metrics import intent_report, measure_intent
from resolvedesk.intent import ITIntentRecognizer
from resolvedesk.retrieval import LocalEmbedding
from resolvedesk.settings import ROOT
from tools.evaluate_flash_service import flash


async def main(output):
    if output.exists():
        raise FileExistsError(output)
    client = flash()
    try:
        controls_path = ROOT / "evaluation/flash_judge_controls_v1.json"
        intent_path = ROOT / "evaluation/holdout_v1.json"
        embedding = LocalEmbedding(ROOT / "data/models/multilingual-e5-small")
        recognizer = ITIntentRecognizer(client, embedding)
        judge = LLMJudge(client, client.model)
        gate = asyncio.Semaphore(3)

        async def recognize(case):
            async with gate:
                return await measure_intent(recognizer, case)

        async def score(case):
            # The judge sees a single candidate, never its label or the other answer.
            async with gate:
                results = {}
                for label in ("preferred", "defective"):
                    scores = await judge.judge(case["question"], case[label], case["evidence"])
                    results[label] = dict(asdict(scores), overall=scores.overall)
                a, b = (results[k]["overall"] for k in ("preferred", "defective"))
                return dict(id=case["id"], scores=results,
                            ordered=None if a is None or b is None else a > b,
                            threshold_agrees=None if a is None or b is None else a >= .75 > b)

        controls = await asyncio.gather(*(score(c) for c in json.loads(controls_path.read_bytes())))
        cases = json.loads(intent_path.read_bytes())["intent_cases"]
        intents = await asyncio.gather(*(recognize(c) for c in cases))
        report = dict(model=client.model, controls=controls, intent=intent_report(intents),
                      embedding=embedding.identity, usage=client.usage_summary(),
                      inputs={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in (controls_path, intent_path)})
        with output.open("x", encoding="utf8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
            f.write("\n")
    finally:
        await client.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--live", action="store_true", required=True)
    asyncio.run(main(parser.parse_args().output))
