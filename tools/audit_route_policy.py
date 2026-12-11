"""Offline paired replay. No provider, E5 execution, or live SQL in the timing."""
import asyncio
import hashlib
import json
import math
import sys
from pathlib import Path
from time import perf_counter
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock

from resolvedesk.intent import ITIntentRecognizer
from resolvedesk.store import Store, Principal
from resolvedesk.services import DeskServices
from resolvedesk.retrieval import HybridKnowledge

ROOT = Path(__file__).resolve().parents[1]
# Standalone hard negatives, ellipsis and explicit/critical escalation.
# New cases have controlled channel votes, never counted as fresh Flash labels.
PROBES = [
    ("你好","greeting","general"), ("查询我的工单状态","ticket_status","general"),
    ("核对本人名下资产列表","asset_lookup","device_service"),
    ("VPN 报 691","vpn_failure","network_endpoint"), ("DNS解析超时","dns_failure","network_endpoint"),
    ("请转人工支持","unknown","escalation"), ("多台电脑集体断网了","dns_failure","escalation"),
    ("同一楼层电脑都无法上网","dns_failure","escalation"), ("不是多台机器无法联网，是我的 VPN 超时","vpn_failure","network_endpoint"),
    ("手册提到“整个办公区断网”是指什么","dns_failure","network_endpoint"),
    ("我还没描述问题","unknown","general"), ("VPN 报 691，同时想申请仓库权限","vpn_failure","network_endpoint"),
    ("改成七天","access_request","account_access"), ("不用转人工，先查 DNS","dns_failure","network_endpoint"),
]

async def main(path):
    src = ROOT/"reports/flash-intents-judge-controls-v2.json"
    old = json.loads(src.read_bytes())["intent"]["results"]
    records = {r["message"]:(r["sources"]["llm"],r["sources"]["embedding"],r["expected"],"historical") for r in old}
    for msg,fine,expected in PROBES:
        scores={fine:.96}
        if "同时" in msg:scores["access_request"]=.86
        records[msg]=({"available":True,"scores":scores,"urgency":1},
                      {"available":True,"scores":{fine:1.},"source":"fixture"},expected,"new_controls")
    class Replay(ITIntentRecognizer):
        async def llm(self,message,*args):
            self.calls+=1
            await asyncio.sleep(.020)
            return dict(records[message][0])
        async def vectors(self,message):
            await asyncio.sleep(.004)
            return dict(records[message.split("\n")[0]][1])
    output={}
    for variant in ("legacy","candidate"):
        engine=Replay(None)
        engine.calls=0
        if variant=="legacy":
            engine.shortcuts=lambda *args:None
            engine.incident=engine.requests_handoff=lambda *args:False
        # Both policies in this December 10 experiment predate repair disambiguation.
        engine.repair_query=lambda *args:None
        rows=[]
        for msg,(_,_,gold,group) in records.items():
            history=[{"role":"user","content":msg}]
            context={}
            if msg=="改成七天":
                history.insert(0,{"role":"assistant","content":"请给出时长"})
                context={"domain":"account_access"}
            for cache in ("miss","hit"):
                start=perf_counter(); calls=engine.calls
                r=await engine.recognize(msg,history,context)
                rows.append(dict(message=msg,group=group,cache=cache,elapsed_ms=(perf_counter()-start)*1000,
                                 model_calls=engine.calls-calls,gold=gold,predicted=r.domain,fine=r.fine_intent,
                                 escalated=r.urgency.value==4 or r.domain=="escalation",clarify=r.needs_clarification,
                                 domains=r.domains,method=r.method))
        summary={}
        for group in ("historical","new_controls"):
            for cache in ("miss","hit"):
                batch=[r for r in rows if r["group"]==group and r["cache"]==cache]
                summary[group+"_"+cache]=dict(n=len(batch),p95_ms=round(sorted(r["elapsed_ms"] for r in batch)[math.ceil(.95*len(batch))-1],3),
                    calls=sum(r["model_calls"] for r in batch),wrong=sum(r["predicted"]!=r["gold"] for r in batch),
                    missed_escalation=sum(r["gold"]=="escalation" and not r["escalated"] for r in batch),
                    false_escalation=sum(r["gold"]!="escalation" and r["escalated"] for r in batch),
                    clarify=sum(r["clarify"] for r in batch))
        output[variant]=dict(summary=summary,rows=rows)
        # Independent service-level pairing. A fresh run for each timed request
        # preserves identical initial task state even when the route cache is hot.
        with TemporaryDirectory(prefix="rd-route-") as temp:
            store=Store(Path(temp)/"route.sqlite3")
            services=DeskServices(store,HybridKnowledge(store),SimpleNamespace(close=AsyncMock()),mcp_configs=[])
            services.roles._intent_recognizer=engine
            engine.cache.clear()
            actor=Principal("bench","employee")
            timed=[]
            try:
                for n,(msg,(_,_,gold,group)) in enumerate(records.items()):
                    history=[{"role":"user","content":msg}]
                    if msg=="改成七天":history.insert(0,{"role":"assistant","content":"请给出时长"})
                    for cache in ("miss","hit"):
                        run,_=store.create_run(actor,msg,f"route-{cache}-{n}")
                        if msg=="改成七天":services.entities.merge(actor,run["id"],"申请仓库权限","account_access")
                        calls=engine.calls
                        start=perf_counter()
                        decision=await services.route(actor,run["id"],msg,history,{})
                        elapsed=(perf_counter()-start)*1000
                        timed.append(dict(id=n,group=group,cache=cache,ms=elapsed,model_calls=engine.calls-calls,
                                          domain=decision["intent"],primary=decision["primary"],method=decision["intent_method"]))
            finally:
                await services.close()
                store.close()
        output[variant]["service_timings"]=timed
        output[variant]["route_p95_ms"]={g+"_"+c:round(sorted(b)[math.ceil(.95*len(b))-1],3)
            for g in ("historical","new_controls") for c in ("miss","hit")
            if (b:=[r["ms"] for r in timed if r["group"]==g and r["cache"]==c])}
    report=dict(source_sha256=hashlib.sha256(src.read_bytes()).hexdigest(),concurrency=1,
                scope="Recognizer and independent DeskServices.route (temporary SQLite). Cold/result-cache warm pairs, sequential requests, concurrent channels, simulated LLM/E5 sleeps 20/4 ms. New controls use scripted votes. Timings affected by local scheduler.",variants=output)
    with path.open("x",encoding="utf8") as out:json.dump(report,out,ensure_ascii=False,indent=1)
    for v in output:print(v,output[v]["summary"],output[v]["route_p95_ms"])

if __name__=="__main__":asyncio.run(main(Path(sys.argv[1])))
