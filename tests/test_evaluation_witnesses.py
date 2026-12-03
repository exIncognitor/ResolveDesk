import asyncio

import pytest

from resolvedesk.evaluations import EvaluationService
from resolvedesk.eval_state import EvalState
from resolvedesk.store import Principal, Store


@pytest.mark.asyncio
async def test_persisted_retrieval_report_distinguishes_rank_and_support_and_old_units(tmp_path):
    store=Store(tmp_path/"evidence.sqlite3")
    staff=Principal("test-evidence","reviewer","support")
    class ScoredKnowledge:
        def search(self,p,query,top_k,mode):
            if query=="VPN error":
                raise RuntimeError("offline fixture")
            target=dict(document_id="manual",section="VPN",content="VPN",title="Guide",citation="C-target",bm25=2)
            adjacent=target | {"section":"VPN 安装之外的配置","citation":"C-other"}
            target["section"]="VPN 安装流程"
            return {"degraded":False,"items":[target | {"cosine":.95 if query=="VPN target" else .2},
                    adjacent | {"cosine":.95 if query=="VPN other" else .2}]}
    service=EvaluationService(store,ScoredKnowledge())
    try:
        with store.db(True) as db:
            for i,kind in enumerate(("target","other","none","error")):
                db.execute("INSERT INTO regression_cases VALUES(?,?,?,?,?,?)",
                           (str(i),staff.tenant,str(i),"VPN "+kind,"manual","安装流程"))
        job=service.submit(staff)
        await asyncio.gather(*list(service.tasks.values()))
        report=service.get(staff,job["job_id"])["result"]
        assert report["evidence_counts"]==dict(target=1,other_only=1,none=1,unmeasured=1)
        first,other,none,error=report["results"]
        assert first["passed"] and other["passed"] and none["passed"] and not error["passed"]
        assert other["evidence"]["witnesses"]==[dict(rank=2,citation="C-other",document="manual",section="VPN 安装之外的配置")]
        assert report["evaluation_errors"]==1 and report["valid_total"]==3
        state=EvalState(store,"partial-historical")
        async def old():return {k:v for k,v in first.items() if k!="evidence"}
        await state.unit("retrieval:0",old)
        resumed=await service._retrieval(staff,state,lambda *_:None)
        assert resumed["evidence_counts"]==dict(target=0,other_only=1,none=1,unmeasured=2)
        assert resumed["results"][0]["passed"] and "evidence" not in resumed["results"][0]
    finally:
        await service.close()
        store.close()
