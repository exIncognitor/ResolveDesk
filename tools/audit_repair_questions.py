"""Replay frozen channel votes and compare with actual preceding policy decisions."""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path

from resolvedesk.intent import ITIntentRecognizer
from resolvedesk.repair_questions import classify

ROOT=Path(__file__).resolve().parents[1]


async def audit():
    channels=ROOT/"reports/flash-intents-judge-controls-v2.json"
    previous=ROOT/"reports/route-policy-final.json"
    controls=ROOT/"evaluation/repair_questions_v1.json"
    inputs=json.loads(channels.read_bytes())["intent"]["results"]
    by_message={r["message"]:r["sources"] for r in inputs}
    baseline={r["message"]:r for r in json.loads(previous.read_bytes())["variants"]["candidate"]["rows"]
              if r["group"]=="historical" and r["cache"]=="miss"}
    class Replay(ITIntentRecognizer):
        async def llm(self,message,*args):
            return dict(by_message[message]["llm"])
        async def vectors(self,message):
            return dict(by_message[message]["embedding"])
    router=Replay(None)
    rows=[]
    for case in inputs:
        msg=case["message"]
        old=baseline[msg]
        new=await router.recognize(msg,[{"role":"user","content":msg}],{})
        rows.append(dict(id=case["id"],message=msg,gold=case["expected"],
                         before=old["predicted"],after=new.domain,old_fine=old["fine"],new_fine=new.fine_intent,
                         before_clarify=old["clarify"],after_clarify=new.needs_clarification,
                         before_escalated=old["escalated"],after_escalated=new.urgency.value==4 or new.domain=="escalation",
                         method=new.method))
    examples=[]
    for message,expected in json.loads(controls.read_bytes())["cases"]:
        q=classify(message)
        actual=q.mode if q else None
        examples.append(dict(message=message,expected=expected,actual=actual,passed=expected==actual))
    return dict(condition="112 recorded model and E5 votes; original domain labels. Controls evaluate only repair selector. No provider, deployment or business data.",
                inputs={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in (channels,previous,controls)},
                before=sum(r["before"]==r["gold"] for r in rows),after=sum(r["after"]==r["gold"] for r in rows),
                gains=[r["id"] for r in rows if r["before"]!=r["gold"]==r["after"]],
                regressions=[r["id"] for r in rows if r["before"]==r["gold"]!=r["after"]],
                rows=rows,controls=examples)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output",type=Path)
    path=parser.parse_args().output
    report=asyncio.run(audit())
    with path.open("x",encoding="utf8",newline="\n") as stream:
        json.dump(report,stream,ensure_ascii=False,indent=2)
    print(report["before"],report["after"],report["gains"],report["regressions"])
    print([r for r in report["controls"] if not r["passed"]])
