"""Replay bilingual figure searches with a pinned public manual and its original PNGs."""
import argparse
import base64
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urljoin

import httpx

from resolvedesk.knowledge_figures import read_figure
from resolvedesk.retrieval import HybridKnowledge, LocalEmbedding
from resolvedesk.store import Principal, Store
from tools.compare_public_figures import pixels
from tools.compare_public_manual import ROOT, digest, write_new


REVISION = "1fe2a3edbeaf6c255e968d706ee350fb862b5d2c"
URL = f"https://raw.githubusercontent.com/microsoft/vscode-docs/{REVISION}/docs/editing/workspaces/workspace-trust.md"
CASES = [
    ("Workspace Trust Restricted Mode tasks dialog", "Which prompt appears if I try to run a task in a workspace I have not trusted?"),
    ("Workspace Trust Restricted Mode debugging dialog", "在尚未信任的工作目录里按 F5 启动调试，会看到什么弹窗？"),
    ("Workspace Trust editor Trusted Folders and Workspaces list", "Where can I see which parent directories I already marked as trusted?"),
    ("Trust this folder dialog", "第一次打开别人发给我的项目，会出现哪个询问是否信任作者的界面？"),
]
ADDITIONAL_CASES = [
    ("Workspace Trust editor workspace settings link", "Which link helps me find settings that do not take effect in restricted mode?"),
    ("PHP extension limited in Restricted Mode hover", "鼠标停在哪能看到 PHP 插件在受限模式下只支持部分功能？"),
    ("Workspace Trust install an extension in Restricted Mode dialog", "Show the warning when adding an extension to an untrusted project."),
    ("Untrusted files dialog", "已信任的窗口里另开一个外部文件时，界面会给我哪些选项？"),
]


def replay(kb, http, compare_modes, additional=False):
    raw = http.get(URL).raise_for_status().content
    content = raw.decode()
    images = dict(re.findall(r"!\[([^\]]+)\]\(([^)]+\.png)\)", content))
    staff = Principal("workspace-trust", "reviewer", "support")
    employee = Principal(staff.tenant, "reader", "user")
    attachments, sources = [], {}
    captions = [caption for caption, _ in CASES]
    if compare_modes:
        captions += ["Workspace Trust editor", "Workspace Trust editor workspace settings link",
                     "PHP extension limited in Restricted Mode hover", "Workspace Trust install an extension in Restricted Mode dialog",
                     "Workspace Trust editor Trust button", "Extension support", "Untrusted files dialog", "Untrusted folder dialog"]
    for caption in captions:
        path = urljoin(URL, images[caption])
        png = http.get(path).raise_for_status().content
        if png.startswith(b"version https://git-lfs.github.com/spec/v1"):
            expected = re.search(rb"oid sha256:([a-f0-9]{64})", png)[1].decode("ascii")
            path = path.replace("raw.githubusercontent.com/", "media.githubusercontent.com/media/")
            png = http.get(path).raise_for_status().content
            if digest(png) != expected:
                raise ValueError("Screenshot differs from its pinned LFS object")
        size, pixel_hash = pixels(png)
        sources[caption] = dict(source=path, size=size, png_sha256=digest(png), rgba_sha256=pixel_hash)
        attachments.append(dict(caption=caption, start=content.index("![" + caption + "]") + 2,
                                png_base64=base64.b64encode(png).decode("ascii")))
    entry = kb.add_many(staff, [dict(document_id="workspace-trust", title="Visual Studio Code Workspace Trust",
        visibility="tenant", content=content, figures=attachments, metadata=dict(material_type="technical_reference",
        source_urls=[URL], applicability=["VS Code Workspace Trust"], domains=["network_endpoint"],
        source_checked_on="2026-11-27", effective_from=1, expires_at=4102444700))])["results"][0]
    kb.publication_action(staff, "workspace-trust", "publish", entry["version"], 1, "Verify pinned screenshots")
    rows = []
    questions = ADDITIONAL_CASES if additional else CASES
    for caption, query, scoped in [(c, q, mode) for mode in ([False, True] if compare_modes else [False]) for c, q in questions]:
        result = kb.search(employee, query, 5, document_id="workspace-trust", figure_only=scoped)
        if result["degraded"]:
            raise RuntimeError("Embedding unavailable")
        ranked = [(i, f) for i, hit in enumerate(result["items"], 1) for f in hit.get("figures", [])
                  if f["caption"] == caption]
        rank, matched = None, None
        if ranked:
            rank, figure = ranked[0]
            returned, encoded = read_figure(kb, employee, figure["citation"], figure["id"])
            size, pixel_hash = pixels(base64.b64decode(encoded))
            matched = (returned == caption and size == sources[caption]["size"]
                       and pixel_hash == sources[caption]["rgba_sha256"])
            if not matched:
                raise ValueError("Returned pixels differ from the attached figure")
        rows.append(dict(query=query, caption=caption, figure_only=scoped, rank=rank, same_pixels=matched, **sources[caption]))
    return dict(source=URL, markdown_sha256=digest(raw), chunks=entry["chunks"], encoder=kb.embedding.identity,
                attachments=sources, rows=rows, metrics={mode:dict(top1=sum(r["rank"]==1 for r in rows if r["figure_only"]==flag),
                top5=sum(r["rank"] is not None for r in rows if r["figure_only"]==flag)) for flag,mode in
                ([(False,"text"),(True,"figure")] if compare_modes else [(False,"text")])},
                scope="Full pinned manual. Rank is the first text chunk carrying the target "
                      "figure. Pixel equality is checked only for retrieved targets. No vision model or peer service.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--compare-modes", action="store_true")
    parser.add_argument("--additional", action="store_true", help="Use four different questions on the same illustrated manual")
    args = parser.parse_args()
    if args.additional and not args.compare_modes:
        parser.error("--additional needs the twelve-image corpus from --compare-modes")
    if args.out.exists():
        parser.error("Choose a new output path")
    with TemporaryDirectory(prefix="resolvedesk-workspace-trust-") as folder, httpx.Client(timeout=30) as http:
        store = Store(Path(folder) / "knowledge.sqlite3")
        try:
            report = replay(HybridKnowledge(store, LocalEmbedding(ROOT / "data/models/multilingual-e5-small")), http,
                            args.compare_modes, args.additional)
        finally:
            store.close()
    write_new(args.out, report)
