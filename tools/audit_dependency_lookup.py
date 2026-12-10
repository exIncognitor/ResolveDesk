"""Offline two-hop controls with real E5, real SQL ACLs, and no model completions."""
import asyncio
import json
import sys
import tempfile
from pathlib import Path

from resolvedesk.diagnostic_retrieval import investigate
from resolvedesk.retrieval import HybridKnowledge, LocalEmbedding
from resolvedesk.store import Principal, Store

ROOT=Path(__file__).resolve().parents[1]
SUPPORT=Principal("fixture","reviewer","support")
EMPLOYEE=Principal("fixture","reader")
SYSTEMS=[("青栎门户","GW-LINNET","北区网络组"),("桥西工时","GW-ASTER","远程接入组"),
         ("琥珀档案","GW-CEDAR","园区运维组"),("清泉排班","GW-PIPIT","基础服务组"),
         ("紫藤仓储","GW-ALDER","终端接入组"),("云杉派车","GW-DIVER","骨干值班组")]

def publish(kb,p,doc,title,body,visibility="tenant"):
    meta=dict(material_type="technical_reference",domains=["network_endpoint"],applicability=["内部网关"],
              source_urls=["https://example.org/synthetic-reference"],effective_from=1,expires_at=4102444700,
              source_checked_on="2026-12-10")
    kb.add(p,doc,title,body,visibility,metadata=meta)
    change(kb,p,doc,"publish")

def change(kb,p,doc,action):
    r=next(x for x in kb.publications(p) if x["document_id"]==doc)
    kb.publication_action(p,doc,action,r["version"],r["revision"],"isolated test fixture")

async def probe(kb,name,key,team,actor=EMPLOYEE,interleave=None):
    q=f"{name}依赖的网关由哪个团队维护？"
    first=kb.search(actor,q,5)
    traces=[]
    async def search(terms):
        result=kb.search(actor,terms,5)
        traces.append({"terms":terms,"documents":[r["document_id"] for r in result["items"]]})
        return result
    async def verify(items):
        if interleave:interleave()
        current=kb.validate_citations(actor,[i["citation"] for i in items])
        return all(i["citation"] in current and all(i.get(k)==v for k,v in current[i["citation"]].items()) for i in items)
    documents=[r["document_id"] for r in first["items"]]
    targets={"app-"+name,"owner-"+key}
    # Same join and output criteria for the one-search baseline. Its second
    # retrieval slot is empty: it may only quote evidence from the first list.
    async def no_more(_):return {"items":[]}
    baseline=None
    if interleave is None:
        a,b,c,_=await investigate(None,q,first,no_more,verify_sources=verify)
        baseline=(a=="completed" and team in b and {r["document_id"] for r in c}==targets
                  and all(r["citation"] in b for r in c))
    status,answer,sources,steps=await investigate(None,q,first,search,verify_sources=verify)
    valid=targets=={r["document_id"] for r in sources} and team in answer and all(r["citation"] in answer for r in sources)
    return dict(question=q,first_docs=documents,single_has_both=targets<=set(documents),single_grounded=baseline,steps=steps,
                searches=traces,answer=answer,status=status,grounded=valid,sources=[r["document_id"] for r in sources])

async def audit(kb):
    for index,(name,key,team) in enumerate(SYSTEMS):
        publish(kb,SUPPORT,"app-"+name,name+" 接入拓扑",f"{name}依赖网关：{key}。")
        publish(kb,SUPPORT,"owner-"+key,"组件登记 "+key,f"{key} 的维护团队：{team}。")
        publish(kb,SUPPORT,"notes-"+str(index),name+" 网关使用说明",f"{name} 的网关维护窗口请查看公告，本文没有维护人员名册。")
    positive=[await probe(kb,*system) for system in SYSTEMS]
    name,key,team=SYSTEMS[0]
    hidden=await probe(kb,name,key,team,actor=Principal("other","reader"))
    revoked=await probe(kb,name,key,team,interleave=lambda:change(kb,SUPPORT,"owner-"+key,"withdraw"))
    after=await probe(kb,name,key,team)
    name,key,team=SYSTEMS[1]
    change(kb,SUPPORT,"owner-"+key,"withdraw")
    publish(kb,SUPPORT,"private-owner","组件登记 "+key,f"{key} 的维护团队：{team}。","private")
    publish(kb,Principal("other","reviewer","support"),"foreign-owner","组件登记 "+key,f"{key} 的维护团队：跨域专组。")
    private=await probe(kb,name,key,team)
    return dict(design="Six synthetic dependency/owner pairs and six distractors. Same corpus, actor, hybrid top-5 and composer. Both policies require both gold sources, correct owner and two citations. Negative cases never allow partial answers.",positive=positive,
                negative=dict(foreign_reader=hidden,withdraw_during_join=revoked,withdraw_before=after,private_and_foreign_owner=private))

async def main(path):
    with tempfile.TemporaryDirectory(prefix="rd-dependency-") as temp:
        store=Store(Path(temp)/"isolated.sqlite3")
        try:
            kb=HybridKnowledge(store,LocalEmbedding(ROOT/"data/models/multilingual-e5-small"))
            report=await audit(kb)
            report["embedding"]=kb.embedding.identity
        finally:store.close()
    with path.open("x",encoding="utf8") as out:json.dump(report,out,ensure_ascii=False,indent=2)
    for r in report["positive"]:print(r["question"],r["single_has_both"],r["grounded"],r["steps"])
    for k,r in report["negative"].items():print(k,r["status"],r["steps"])
    assert all(r["grounded"] for r in report["positive"])
    assert all(r["status"]=="awaiting_input" and not r["sources"] for r in report["negative"].values())

if __name__=="__main__":asyncio.run(main(Path(sys.argv[1])))
