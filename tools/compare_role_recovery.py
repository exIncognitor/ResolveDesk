"""Hold a previously unhealthy specialist's probe open in two independent worker processes."""
import argparse
import asyncio
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace


def participant(mode, root, database, ready, start, reports, release):
    sys.path.insert(0,str(root))
    if mode=="reference":
        from agents import agent_orchestrator as source
        if Path(source.__file__).resolve() != root/"agents/agent_orchestrator.py":
            raise RuntimeError("Different reference loaded")
        node=source.TechnicalAgent(None,"fixture")
        node.stats.set_penalty(.9)
        node.stats.retry_at=source.time.monotonic()-1
        async def exercise():
            entered=asyncio.Event()
            async def hold(req):
                entered.set()
                if not await asyncio.to_thread(release.wait,20):
                    raise TimeoutError("Reference probe was not released")
                return SimpleNamespace(status="success",content="fixture",tools_used=[],tool_traces=[])
            node._call_llm=hold
            request=SimpleNamespace(request_id="first",message="fixture")
            running=asyncio.create_task(node.handle(request))
            await asyncio.wait_for(entered.wait(),5)
            second=await asyncio.wait_for(node.handle(SimpleNamespace(request_id="second",message="fixture")),2)
            reports.put(dict(pid=os.getpid(),admitted=True,second_declined=second.error_code=="agent_busy"))
            if not (await running).success:
                raise RuntimeError("Probe result was not recorded")
        ready.put(True)
        if not start.wait(20):
            raise TimeoutError("Missing start")
        asyncio.run(exercise())
    else:
        from resolvedesk.store import Store
        from resolvedesk.role_recovery import RoleRecovery
        store=Store(database)
        try:
            gate=RoleRecovery(store)
            ready.put(True)
            if not start.wait(20):
                raise TimeoutError("Missing start")
            allowed,probe,ticket=gate.admit("benchmark","technical",True,2,30)
            second=gate.admit("benchmark","technical",True,2,30)
            reports.put(dict(pid=os.getpid(),admitted=allowed and probe,second_declined=not second[0]))
            if not release.wait(20):
                raise TimeoutError("Local probe was not released")
            if probe and not gate.finish("benchmark","technical",ticket,True,30):
                raise RuntimeError("Current ticket was rejected")
        finally:
            store.close()


def compare(mode,root,dbfile):
    ctx=multiprocessing.get_context("spawn")
    ready,start,reports,release=ctx.Queue(),ctx.Event(),ctx.Queue(),ctx.Event()
    children=[]
    try:
        for _ in range(2):
            p=ctx.Process(target=participant,args=(mode,root,dbfile,ready,start,reports,release))
            p.start()
            children.append(p)
        for _ in children:ready.get(timeout=20)
        start.set()
        rows=[reports.get(timeout=20) for _ in children]
        if len({r["pid"] for r in rows})!=2 or not all(r["second_declined"] for r in rows):
            raise ValueError("The two workers did not isolate repeated local admissions")
    finally:
        release.set()
        start.set()
        for p in children:
            p.join(timeout=10)
            if p.is_alive():
                p.terminate()
                p.join()
        ready.close()
        reports.close()
    if any(p.exitcode for p in children):
        raise RuntimeError("Benchmark worker failed")
    return dict(workers=rows,live_probe_admissions=sum(r["admitted"] for r in rows))


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference-root",required=True,type=Path)
    parser.add_argument("--out",required=True,type=Path)
    args=parser.parse_args()
    if args.out.exists():
        parser.error("Choose a new output path")
    from resolvedesk.monitoring import Monitor
    from resolvedesk.role_recovery import RoleRecovery
    from resolvedesk.store import Store
    reference=args.reference_root.resolve()
    current=Path(__file__).resolve().parents[1]
    with TemporaryDirectory(prefix="rd-role-comparison-") as scratch:
        path=Path(scratch)/"isolated.sqlite3"
        store=Store(path)
        try:
            Monitor(store)
            gate=RoleRecovery(store)
            gate.admit("benchmark","technical",True,1,30)
            with store.db(True) as db:db.execute("UPDATE role_recovery SET deadline=0 WHERE tenant='benchmark' AND role='technical'")
            peer=compare("reference",reference,path)
            local=compare("local",current,path)
            admitted,probe,_=gate.admit("benchmark","technical",True,3,30)
            if not admitted or probe:
                raise ValueError("A fresh reader did not observe recovery")
        finally:
            store.close()
    report=dict(method="Two independent processes, one technical role, cooldown already elapsed. Reference calls "
                       "the supplied TechnicalAgent.handle with a held, controlled model reply; ResolveDesk calls "
                       "the shared role admission path using one isolated SQLite database. Completion is held until "
                       "both workers report. This tests admission scope, not response quality or fault recovery time.",
                reference=peer,resolvedesk=local,shared_recovery_visible=True,paid_calls=0,
                source_sha256={k:hashlib.sha256(p.read_bytes()).hexdigest() for k,p in
                    (("reference",reference/"agents/agent_orchestrator.py"),("resolvedesk",current/"resolvedesk/role_recovery.py"),
                     ("replay",Path(__file__)))})
    with args.out.open("x",encoding="utf-8") as output:json.dump(report,output,ensure_ascii=False,indent=2)
    print(peer["live_probe_admissions"],local["live_probe_admissions"])
