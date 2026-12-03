"""Compare finding a diagram handle in five hits, then verify the pixels served for that handle."""
import argparse
import base64
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from PIL import Image

from resolvedesk.knowledge_figures import read_figure
from resolvedesk.retrieval import HybridKnowledge, LocalEmbedding
from resolvedesk.store import Principal, Store
from tools.compare_public_manual import PUBLIC, ROOT, digest, write_new


CASES = [
    (19, "Figure 19. Low-speed external clock source AC timing diagram", "low-speed external clock source AC timing diagram"),
    (20, "Figure 20. Typical application with an 8 MHz crystal", "查手册里的 8 MHz 晶体典型应用接线图"),
    (27, "Figure 27. Recommended NRST pin protection", "Which illustration shows the recommended protection circuit for the NRST pin?"),
]


def pixels(raw):
    with Image.open(BytesIO(raw),formats=["PNG"]) as im:
        return im.size, digest(im.convert("RGBA").tobytes())


def compare(kb,http):
    suite=json.loads((ROOT/"evaluation/public_manual_ds13560.json").read_bytes())
    raw=http.get(suite["source"]).raise_for_status().content
    if digest(raw)!=suite["sha256"]:
        raise ValueError("Manual revision changed")
    content=raw.decode()
    staff,employee=Principal("figure-benchmark","reviewer","support"),Principal("figure-benchmark","reader","user")
    figures,originals=[],{}
    for number,caption,_ in CASES:
        path=f"figures/STM32G0/DS13560/DS13560-F{number}.png"
        source=http.get(PUBLIC+"/artifacts/"+path).raise_for_status().content
        originals[caption]=(path,digest(source),pixels(source))
        figures.append(dict(caption=caption,png_base64=base64.b64encode(source).decode()))
    entry=kb.add_many(staff,[dict(document_id=suite["document"],title=suite["title"],content=content,figures=figures,
        visibility="tenant",metadata={"material_type":"technical_reference","applicability":suite["applicability"],
                                     "source_urls":[suite["publisher_url"]],"domains":["device_service"],
                                     "source_checked_on":"2026-11-27","effective_from":1,"expires_at":4102444700})])["results"][0]
    kb.publication_action(staff,"DS13560","publish",entry["version"],1,"Isolated public figure evaluation")
    rows=[]
    for number,caption,query in CASES:
        path,source_sha,expected=originals[caption]
        peer=http.post(PUBLIC+"/api/v2/search",json={"query":query,"top_k":5,"detail":"full",
             "scope":{"docs":["DS13560"],"targets":[],"doc_types":[]}}).raise_for_status().json()
        if peer["generation"]!=suite["peer_generation"] or peer.get("degraded"):
            raise RuntimeError("Invalid reference search")
        ref=next((h["rank"] for h in peer["hits"] if h["doc"]["doc_id"]=="DS13560" and
                  h["chunk"]["kind"]=="figure" and h.get("links",{}).get("image_path")==path),None)
        ours=kb.search(employee,query,5,document_id="DS13560")
        if ours["degraded"]:
            raise RuntimeError("Embedding unavailable")
        ranked=[(rank,f) for rank,h in enumerate(ours["items"],1) for f in h.get("figures",[]) if f["caption"]==caption]
        # Read the actual stored asset even if the caption didn't make it into top five.
        offset=content.index(caption)
        with kb.store.db() as db:
            f=db.execute("SELECT f.chunk_id,f.figure_id FROM knowledge_figures f JOIN chunks c ON c.id=f.chunk_id "
                         "WHERE c.tenant=? AND c.document_id=? AND c.version=? AND f.source_start=?",
                         (employee.tenant,"DS13560",entry["version"],offset)).fetchone()
        citation,figure_id="C-"+f["chunk_id"],f["figure_id"]
        returned,encoded=read_figure(kb,employee,citation,figure_id)
        if returned!=caption or pixels(base64.b64decode(encoded))!=expected:
            raise ValueError("Different pixels or caption")
        if ranked and (ranked[0][1]["citation"],ranked[0][1]["id"])!=(citation,figure_id):
            raise ValueError("Search returned a different figure")
        rows.append(dict(number=number,caption=caption,query=query,source_path=path,png_sha256=source_sha,
                    shape=expected[0],rgba_sha256=expected[1],pixel_match=True,peer_rank=ref,
                    local_rank=ranked[0][0] if ranked else None,local_citation=citation))
    return dict(manual_sha256=suite["sha256"],chunks=entry["chunks"],encoder=kb.embedding.identity,rows=rows,
                scope="Three human-selected figures in DS13560, the full manual text and only these three attached PNGs locally. Real public search vs local native BM25 and E5 exact cosine in isolated SQLite. A hit must expose the specified image handle. Pixel equality checks the asset reader separately from rank. No model interprets the diagrams.")


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,required=True)
    args=parser.parse_args()
    if args.out.exists():
        raise FileExistsError("Choose a new output path")
    with TemporaryDirectory(prefix="resolvedesk-figure-benchmark-") as folder, httpx.Client(timeout=30) as http:
        store=Store(Path(folder)/"knowledge.sqlite3")
        try:
            report=compare(HybridKnowledge(store,LocalEmbedding(ROOT/"data/models/multilingual-e5-small")),http)
        finally:
            store.close()
    write_new(args.out,report)
