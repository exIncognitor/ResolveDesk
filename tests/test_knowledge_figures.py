import base64
from io import BytesIO
import json
from pathlib import Path

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from PIL import Image, PngImagePlugin
import pytest

from resolvedesk.eval_sandbox import EvalSandbox, freeze
from resolvedesk.eval_state import EvalState
from resolvedesk.knowledge_figures import read_figure
from resolvedesk.retrieval import HybridKnowledge
from resolvedesk.store import Principal
from test_current_mcp import environment
from test_database_backends import postgres_store
from test_knowledge_governance import change, knowledge, metadata
from test_resolvedesk import SUPPORT, USER, FOREIGN


def png(color):
    stream=BytesIO()
    tags=PngImagePlugin.PngInfo()
    tags.add_text("comment","not-for-publishing")
    Image.new("RGB",(5,3),color).save(stream,format="PNG",pnginfo=tags)
    return base64.b64encode(stream.getvalue()).decode()


def diagram(color="red",visibility="tenant"):
    return dict(document_id="dock",title="扩展坞维修",content="# 设备\n\n图一 扩展坞接口",
                visibility=visibility,metadata=metadata(),figures=[dict(caption="图一 扩展坞接口",png_base64=png(color))])


def publish(kb,d):
    kb.add_many(SUPPORT,[d])
    change(kb,doc=d["document_id"])
    hit,=kb.search(SUPPORT,"扩展坞",mode="bm25")["items"]
    fig,=hit["figures"]
    assert fig["citation"]==hit["citation"] and "png_base64" not in json.dumps(hit)
    return fig


def test_repeated_caption_and_atomic_batch_rejection(knowledge):
    doc=diagram()
    doc["content"]+="\n\n图一 扩展坞接口"
    with pytest.raises(ValueError, match="repeated caption"):
        knowledge.add_many(SUPPORT,[doc])
    doc["figures"][0]["start"]=doc["content"].rindex("图一")
    fig=publish(knowledge,doc)
    assert fig["start"]==doc["figures"][0]["start"]
    bad=diagram()|{"document_id":"bad"}
    bad["figures"][0]["png_base64"]=base64.b64encode(b"not an image").decode()
    with pytest.raises(ValueError):
        knowledge.add_many(SUPPORT,[diagram("blue"),bad])
    assert read_figure(knowledge,USER,fig["citation"],fig["id"])[0]==fig["caption"]


@pytest.mark.services
def test_postgres_figure_replacement_revokes_old_pixels(postgres_store):
    kb=HybridKnowledge(postgres_store)
    old=publish(kb,diagram())
    assert kb.add_many(SUPPORT,[diagram()])["results"][0]["unchanged"]
    changed=kb.add_many(SUPPORT,[diagram("blue")])["results"][0]
    assert not changed["unchanged"] and kb.publications(SUPPORT)[0]["state"]=="draft"
    with pytest.raises(KeyError):read_figure(kb,USER,old["citation"],old["id"])
    with kb.store.db() as db:
        assert db.execute("SELECT COUNT(*) FROM knowledge_figures").fetchone()[0]==1
    change(kb,doc="dock")
    new,=kb.search(USER,"扩展坞",mode="bm25")["items"][0]["figures"]
    assert new["id"]!=old["id"] and new["citation"]!=old["citation"]


@pytest.mark.asyncio
async def test_browser_bytes_and_mcp_native_image_respect_live_publication(environment):
    _,kb,model,_,app=environment
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app),base_url="http://localhost",
                                     headers={"Authorization":"Bearer alice"}) as http:
            upload=await http.post("/knowledge/documents",json=diagram(),headers={"Authorization":"Bearer support"})
            assert upload.status_code==200
            listing = (await http.get("/knowledge/publications",headers={"Authorization":"Bearer support"})).json()
            draft = next(d for d in listing if d["document_id"]=="dock")
            figure, = draft["figures"]
            review = f"/knowledge/publications/dock/versions/{draft['version']}/figures/{figure['id']}"
            assert (await http.get(review)).status_code==403
            assert (await http.get(review,headers={"Authorization":"Bearer foreign"})).status_code==404
            assert (await http.get(review,headers={"Authorization":"Bearer support"})).headers["content-type"]=="image/png"
            query = {"query":"扩展坞","document_id":"dock","figure_only":True}
            assert not (await http.post("/knowledge/search",json=query)).json()["items"]
            change(kb,doc="dock")
            hit=(await http.post("/knowledge/search",json=query)).json()["items"][0]
            fig,=hit["figures"]
            assert fig["start"]==diagram()["content"].index(fig["caption"])
            path=f"/knowledge/citations/{fig['citation']}/figures/{fig['id']}"
            doc=(await http.get("/knowledge/documents/dock")).json()
            assert doc["items"][0]["figures"]==[fig]
            img=(await http.get(path)).raise_for_status()
            assert img.headers["cache-control"]=="private, no-store" and img.headers["content-type"]=="image/png"
            with Image.open(BytesIO(img.content)) as result:
                assert result.size==(5,3) and result.getpixel((1,1))==(255,0,0,255)
                assert "comment" not in result.info
            assert (await http.get(path,headers={"Authorization":"Bearer foreign"})).status_code==404
            async with streamable_http_client("http://localhost/mcp/knowledge/",http_client=http) as (rd,wr,_):
                async with ClientSession(rd,wr) as session:
                    await session.initialize()
                    refs = await session.call_tool("search_local_knowledge",query)
                    assert refs.structuredContent["results"][0]["figures"]==[fig]
                    args={"citation":fig["citation"],"figure_id":fig["id"]}
                    result=await session.call_tool("view_figure",args)
                    assert not result.isError and result.content[0].text.endswith("["+fig["citation"]+"]")
                    assert result.content[1].type=="image" and base64.b64decode(result.content[1].data)==img.content
                    change(kb,action="withdraw",doc="dock")
                    assert (await session.call_tool("view_figure",args)).isError
            assert (await http.get(path)).status_code==404
            kb.add_many(SUPPORT,[diagram("blue","private")])
            assert (await http.get(review,headers={"Authorization":"Bearer support"})).status_code==404
            private = kb.governance.list(SUPPORT,document_id="dock")[0]
            with pytest.raises(KeyError):
                kb.governance.review_figure(Principal(SUPPORT.tenant,"other-support","support"),
                                            "dock",private["version"],private["figures"][0]["id"])
    model.messages.create.assert_not_called()


@pytest.mark.asyncio
async def test_frozen_pixels_survive_source_withdrawal_without_copying_private_figures(knowledge,tmp_path):
    kb=knowledge
    fig=publish(kb,diagram())
    private=diagram("blue","private")|{"document_id":"private"}
    kb.add_many(SUPPORT,[private])
    change(kb,doc="private")
    private_fig=kb.search(SUPPORT,"扩展坞",document_id="private",mode="bm25")["items"][0]["figures"][0]
    for who in (USER,FOREIGN):
        with pytest.raises(KeyError):read_figure(kb,who,private_fig["citation"],private_fig["id"])
    manifest=freeze(EvalState(kb.store,"figure-job"),SUPPORT,{"assets":[]},Path(__file__).resolve().parents[1])
    assert len(manifest["figures"])==1
    change(kb,action="withdraw",doc="dock")
    sandbox=EvalSandbox(kb.store,kb,manifest,tmp_path/"sandbox")
    try:
        await sandbox.open(SUPPORT)
        caption, encoded=read_figure(sandbox.kb,USER,fig["citation"],fig["id"])
        assert caption==fig["caption"] and base64.b64decode(encoded).startswith(b"\x89PNG")
    finally:
        await sandbox.close()
