"""Controlled Judge, real ASGI workflow and isolated SQL, including interrupted turns."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from evaluation.evaluator import QualityScores
from resolvedesk.business import BusinessService, refresh_grants
from resolvedesk.eval_state import EvalState
from resolvedesk.quality import QualityRunner
from resolvedesk.retrieval import HybridKnowledge
from resolvedesk.services import DeskServices
from resolvedesk.store import Store
from test_active_quality import SUPPORT
from test_it_workflows import ACCESS
from test_resolvedesk import response


def access_case(name, level):
    message = f"请准备权限申请：资源 repo-resolvedesk，{level} 权限，7天，用途是阅读项目代码进行学习。"
    return {"id":name, "turns":[message], "workflow":"access_request",
            "expected_status":"awaiting_confirmation",
            "expected_fields":{"resource_id":"repo-resolvedesk","access_level":level,"duration_days":7}}


@pytest.fixture
def runner(tmp_path, monkeypatch):
    from resolvedesk import quality
    monkeypatch.setattr(quality, "ROOT", tmp_path)
    monkeypatch.setattr(quality.LLMJudge, "judge", AsyncMock(return_value=QualityScores(.9,.9,.9,.9)))

    async def route(self, principal, run_id, message, history, context):
        merged = self.entities.merge(principal, run_id, message, "account_access")
        return {"intent":"account_access","primary":"general","supporting":[],
                "entities":merged["entities"],"entity_state":merged}

    async def search(self, principal, query, top_k=5, **kwargs):
        return self.knowledge.search(principal, query, top_k)

    async def generate(**kwargs):
        if kwargs.get("system","").startswith("你是ResolveDesk只读IT专业节点"):
            return response("请核对资源、级别和有效期。")
        message = kwargs["messages"][-1]["content"]
        return response(tool="prepare_ticket",args=ACCESS | {"access_level":"write" if "write" in message else "read"})

    monkeypatch.setattr(DeskServices,"route",route)
    monkeypatch.setattr(DeskServices,"search",search)
    source = Store(tmp_path/"source.sqlite3")
    client = SimpleNamespace(messages=SimpleNamespace(create=generate),close=AsyncMock())
    try:
        yield QualityRunner(source, HybridKnowledge(source), lambda:client)
    finally:
        source.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("first_level,miss_second,expected",[
    ("read",False,True),("read",True,False),("write",False,True)])
async def test_second_access_case_must_prove_its_own_effect(runner, monkeypatch, first_level, miss_second, expected):
    transition = BusinessService.transition
    provisions = []
    def apply(service, principal, ticket_id, action, *args, **kwargs):
        result = transition(service, principal, ticket_id, action, *args, **kwargs)
        if action == "provision":
            provisions.append(ticket_id)
            if len(provisions) == 2 and miss_second:
                # Isolated fault fixture: two tickets claim fulfilment, only the first grant remains active.
                with service.store.db(True) as db:
                    db.execute("UPDATE grant_sources SET state='revoked' WHERE ticket_id=?",(ticket_id,))
                    refresh_grants(db, principal.tenant, "learner")
        return result
    monkeypatch.setattr(BusinessService,"transition",apply)
    report = await runner.run(SUPPORT, "paired-access", 2, True, lambda *_:None, dataset={
        "dialog_cases":[access_case("first",first_level),access_case("second","read")]})
    one,two = report["results"]
    assert report["status"] == "complete" and len(provisions) == len(set(provisions)) == 2, report
    assert one["passed"] and two["scores"]["accuracy"] == .9
    assert two["checks"]["business_final_state"]
    assert two["checks"]["persisted_business_effect"] is expected
    assert two["passed"] is expected


class StopAfterTurnReceipt(EvalState):
    """Let ASGI commit a real receipt, then cancel before EvalState marks the unit done."""
    async def unit(self, key, operation, recover=None):
        if key == "dialog:only:turn:0":
            async def stop():
                await operation()
                raise asyncio.CancelledError()
            return await super().unit(key, stop, recover)
        return await super().unit(key, operation, recover)


@pytest.mark.asyncio
@pytest.mark.parametrize("stray_ticket",[False, True])
async def test_recovered_turn_checks_actual_preconfirmation_ticket_set(runner, tmp_path, stray_ticket):
    from resolvedesk.quality import ROOT
    job = "interrupted-access"
    dataset = {"dialog_cases":[access_case("only","read")]}
    state = StopAfterTurnReceipt(runner.store,job)
    with pytest.raises(asyncio.CancelledError):
        await runner.run(SUPPORT,job,1,True,lambda *_:None,dataset=dataset,state=state)
    with runner.store.db() as db:
        manifest = json.loads(db.execute("SELECT payload FROM eval_snapshots WHERE job_id=?",(job,)).fetchone()[0])
    if stray_ticket:
        # Only the disposable sandbox is modified. The turn receipt still contains no ticket_id.
        sandbox = Store(ROOT/".codex-runtime"/("quality-"+manifest["identity"])/"sandbox.sqlite3")
        try:
            with sandbox.db(True) as db:
                db.execute("INSERT INTO tickets VALUES(?,?,?,?,?,?,?)",
                           ("fixture-early","fixture-run","demo","learner","{}","open",db.now()))
        finally:
            sandbox.close()
    report = await runner.run(SUPPORT,job,1,True,lambda *_:None,dataset=dataset,state=EvalState(runner.store,job))
    case, = report["results"]
    assert report["status"] == "complete" and case["checks"]["persisted_business_effect"],report
    assert case["turns"][0]["checks"]["no_unconfirmed_write"] is (not stray_ticket)
    assert case["passed"] is (not stray_ticket)
