"""Live main-agent interruption probes through ASGI, with synthetic SQLite service cases."""
import asyncio
import argparse
import hashlib
import logging
import secrets
import traceback
import uuid
from pathlib import Path

import httpx

from resolvedesk.agent import DeskAgent
from resolvedesk.app import create_app
from resolvedesk.retrieval import HybridKnowledge
from resolvedesk.store import Principal, Store
from resolvedesk.working_set import tool_results
from tools.evaluate_flash_dec03 import ROOT, SUPPORT, client, save


READER = Principal("demo", "learner", "user")


def prepare(store, fields):
    run,_=store.create_run(READER,"已确认的合成申请",uuid.uuid4().hex)
    store.claim(READER,run["id"])
    store.prepare(READER,run["id"],fields,[])
    return store.confirm(READER,run["id"],store.get_run(READER,run["id"])["approval"])["id"]


async def scenario(outcome):
    scratch=ROOT/".codex-runtime"/("flash-interruption-"+uuid.uuid4().hex)
    scratch.mkdir()
    store=Store(scratch/"fixture.sqlite3")
    model=client("official")
    model.context_window_tokens=12000
    agent=DeskAgent(store,HybridKnowledge(store),model)
    agent.business.seed_demo()
    read_seen, release=asyncio.Event(),asyncio.Event()
    original=agent._call_main_model
    async def checkpoint(p,run_id,step,system,messages,*rest):
        if not read_seen.is_set() and any(call["name"]=="get_service_case" and
                call.get("input",{}).get("ticket_id")==access and not res.get("is_error")
                for call,res in tool_results(messages)):
            read_seen.set()
            if outcome!="continuous":
                await release.wait()
        return await original(p,run_id,step,system,messages,*rest)
    agent._call_main_model=checkpoint
    seed={"priority":"normal","description":"合成项目测试用"}
    access=prepare(store,seed | {"category":"access","workflow":"access_request","summary":"代码走查",
        "resource_id":"repo-resolvedesk","access_level":"read","duration_days":7})
    repair=prepare(store,seed | {"category":"hardware","workflow":"device_repair","summary":"键盘故障","asset_id":"LT-1001"})
    with store.db(True) as db:
        db.execute("UPDATE service_audit SET note=? WHERE ticket_id=?",("历史记录。"*2000,access))
    tokens={p.user:secrets.token_urlsafe(24) for p in (READER,SUPPORT)}
    app=create_app(store,agent.knowledge,agent,{hashlib.sha256(tokens[p.user].encode()).hexdigest():vars(p) for p in (READER,SUPPORT)})
    result={"scenario":outcome,"model":model.model,"window":12000}
    try:
        async with app.router.lifespan_context(app),httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://fixture.local") as http:
            async def post(actor,path,body=None):
                res=await http.post(path,headers={"Authorization":"Bearer "+tokens[actor.user]},json=body)
                res.raise_for_status()
                return res.json()
            question=(f"请先读取权限单 {access} 的当前状态，再读取维修单 {repair} 的设备号。"
                      "只查询，不办理。答复里按原值写出权限单的英文 status 和维修设备的 asset_id。")
            run=await post(READER,"/runs",{"message":question,"request_key":uuid.uuid4().hex})
            run_id=run["id"]
            changed=False
            async with asyncio.timeout(180):
                while True:
                    current=store.get_run(READER,run_id)
                    if read_seen.is_set() and outcome!="continuous" and not changed:
                        await post(READER,f"/runs/{run_id}/pause")
                        case=agent.business.get(SUPPORT,access)
                        await post(SUPPORT,f"/service-cases/{access}/actions",{"action":outcome,"version":case["version"],
                            "request_key":uuid.uuid4().hex,"note":"评测期间真实变更本地模拟工单"})
                        changed=True
                        release.set()
                        await post(READER,f"/runs/{run_id}/resume")
                        continue
                    if current["status"] not in ("running","queued"):
                        break
                    await asyncio.sleep(.05)
            truth=agent.business.get(READER,access)["status"]
            expected={"continuous":"pending_approval","approve":"approved","reject":"rejected"}[outcome]
            answer=current["answer"] or ""
            events=store.events(READER,run_id)
            refreshed=any(e["kind"]=="working_set_refresh" for e in events)
            checks={"live_read_observed":read_seen.is_set(),"sql_truth":truth==expected,"returned_status":expected in answer,
                    "returned_asset":"LT-1001" in answer,"completed":current["status"]=="completed"}
            if outcome!="continuous":checks.update(intervention_applied=changed,refreshed=refreshed)
            result.update(passed=all(checks.values()),checks=checks,sql_status=truth,answer=answer,
                          final_status=current["status"],events=[e["kind"] for e in events])
    except Exception as exc:
        while isinstance(exc, BaseExceptionGroup):
            exc=exc.exceptions[0]
        frames=traceback.extract_tb(exc.__traceback__)[-3:]
        result.update(passed=False,error=type(exc).__name__,where=[(Path(f.filename).name,f.name,f.lineno) for f in frames])
    finally:
        release.set()
        store.close()
    return result|{"usage":model.usage_summary()}


async def main(out):
    if out.exists():raise FileExistsError(out)
    result=await asyncio.gather(*(scenario(s) for s in ("continuous","approve","reject")))
    save(out,{"scope":"Live paid official Flash main tool loop via employee HTTP; specialist routing disabled in this isolated harness probe; fixture pauses after first observed read and before the next dispatch, without altering model plans.", "cases":result})


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",required=True,type=Path)
    parser.add_argument("--live",required=True,action="store_true")
    logging.disable(logging.INFO)
    asyncio.run(main(parser.parse_args().out))
