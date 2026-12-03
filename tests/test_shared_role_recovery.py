import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import AsyncMock

import pytest

from core.intent_recognizer import UrgencyLevel
from resolvedesk.intent import ITIntentResult
from resolvedesk.monitoring import Monitor
from resolvedesk.role_recovery import RoleRecovery
from resolvedesk.services import DeskServices
from test_database_backends import postgres_store
from test_it_execution import environment, model_for
from test_resolvedesk import USER


@pytest.mark.asyncio
async def test_workers_share_one_role_probe_and_an_ordinary_result_cannot_recover_it(environment):
    store, kb = environment
    workers = [DeskServices(store,kb,model_for(),mcp_configs=[]) for _ in range(2)]
    run,_ = store.create_run(USER,"VPN 连接超时","shared-routing")
    store.claim(USER,run["id"])
    args = (USER,run["id"],run["message"],[],{})
    async def route(worker):
        return await worker.route(*args)
    try:
        for worker in workers:
            worker.probe_cooldown=.3
            worker.roles._intent_recognizer.recognize=AsyncMock(return_value=ITIntentResult(
                "network_endpoint","vpn_failure",["network_endpoint"],.95,UrgencyLevel.LOW,{},{},"fixture",0))
        ordinary = await route(workers[0])
        for _ in range(9):
            workers[0].monitor.record(USER.tenant,"agent","technical",False)
        assert [r["primary"] for r in await asyncio.gather(*(route(w) for w in workers))]==["general","general"]
        await asyncio.sleep(.32)
        attempts=await asyncio.gather(*(route(w) for w in workers))
        assert sum(r["recovery_probe"] for r in attempts)==1
        # A normal pre-failure request finishes while the elected probe is still running.
        await workers[0].consult(*args,ordinary)
        assert (await route(workers[0]))["primary"]=="general"
        winner=next(r for r in attempts if r["recovery_probe"])
        # An unavailable monitor sample must not reset the last shared admission decision.
        refresh=workers[0].monitor.refresh
        def unavailable(*args):
            raise RuntimeError("unavailable sample")
        workers[0].monitor.refresh=unavailable
        try:
            uncertain=await route(workers[0])
            assert not uncertain["monitor_available"] and uncertain["primary"]=="general"
        finally:
            workers[0].monitor.refresh=refresh
        # A different service instance can finish a recovered/checkpointed route.
        await workers[1].consult(*args,winner)
        assert all(r["primary"]=="technical" and not r["recovery_probe"]
                   for r in await asyncio.gather(*(route(w) for w in workers)))
    finally:
        for worker in workers:
            await worker.close()


@pytest.mark.services
def test_postgres_only_one_ticket_survives_concurrency_expiry_and_late_results(postgres_store):
    store=postgres_store
    Monitor(store)
    recovery=RoleRecovery(store)
    key=("probe-tenant","technical")
    def expire():
        with store.db(True) as db:
            db.execute("UPDATE role_recovery SET deadline=0 WHERE tenant=? AND role=?",key)
    assert recovery.admit(*key,True,1,30)==(False,False,None)
    expire()
    barrier=Barrier(6,timeout=10)
    def concurrent(_):
        barrier.wait()
        return RoleRecovery(store).admit(*key,True,2,30)
    with ThreadPoolExecutor(max_workers=6) as pool:
        admissions=list(pool.map(concurrent,range(6)))
    (first,)=[ticket for allowed,probe,ticket in admissions if allowed and probe]
    assert admissions.count((False,False,None))==5
    assert recovery.admit(*key,False,1,30)==(False,False,None)  # Stale healthy snapshot.
    assert recovery.admit("other-tenant",key[1],False,2,30)==(True,False,None)
    assert recovery.admit(key[0],"billing",False,2,30)==(True,False,None)
    expire()
    assert not recovery.finish(*key,first,True,30)
    allowed,probe,second=recovery.admit(*key,True,3,30)
    assert allowed and probe and second!=first
    assert not recovery.finish(*key,first,False,30)
    assert recovery.finish(*key,second,True,30)
    allowed,probe,generation=recovery.admit(*key,True,4,30)
    assert allowed and not probe and generation!=second
    assert not recovery.finish(*key,second,False,30)
    assert recovery.finish(*key,generation,False,30)
    assert recovery.admit(*key,True,5,30)==(False,False,None)
    assert not recovery.finish(*key,generation,True,30)
