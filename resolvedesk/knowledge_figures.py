"""Caption-anchored manual figures. Search indexes text; pixels are read through a live citation."""
import base64
import hashlib
from io import BytesIO
import re

from pydantic import BaseModel, ConfigDict, Field

from resolvedesk.knowledge_governance import readable


MAX_PNG_BYTES = 1024 * 1024
MAX_PIXELS = 4_000_000
MAX_FIGURES = 12


class FigureInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    caption: str = Field(min_length=1, max_length=200)
    png_base64: str = Field(min_length=1, max_length=4*((MAX_PNG_BYTES+2)//3))
    start: int | None = Field(default=None, ge=0)


def safe_png(encoded):
    from PIL import Image
    try:
        raw = base64.b64decode(encoded, validate=True)
        if len(raw)>MAX_PNG_BYTES:
            raise ValueError("PNG exceeds 1 MiB")
        with Image.open(BytesIO(raw), formats=["PNG"]) as image:
            if image.width*image.height>MAX_PIXELS or image.n_frames!=1:
                raise ValueError("Expected a single PNG frame of at most four megapixels")
            image.verify()
        with Image.open(BytesIO(raw), formats=["PNG"]) as image:
            rgba = image.convert("RGBA")
            rgba.info.clear()
            output = BytesIO()
            rgba.save(output, format="PNG")
            canonical = output.getvalue()
            if len(canonical)>MAX_PNG_BYTES:
                raise ValueError("Decoded figure exceeds the storage limit")
            return canonical, rgba.width, rgba.height
    except (ValueError, OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("Expected a valid, single-frame PNG within the figure limits") from exc


def prepare_figures(content, chunks, values):
    if not isinstance(values,list) or len(values)>MAX_FIGURES:
        raise ValueError("Invalid figure list")
    figures = {}
    for value in values:
        item = FigureInput.model_validate(value)
        caption = item.caption
        if not caption.strip() or "\n" in caption or "\r" in caption:
            raise ValueError("Figure caption must be one nonblank line")
        pos = item.start
        if pos is None:
            pos = content.find(caption)
            if pos<0 or content.find(caption,pos+1)>=0:
                raise ValueError("Provide the exact source offset for a repeated caption")
        if not content.startswith(caption,pos):
            raise ValueError("Caption does not match the document at this offset")
        chunk = next((c for c in chunks if c["start"]<=pos and pos+len(caption)<=c["end"]),None)
        if chunk is None or pos in figures:
            raise ValueError("Each figure needs its own caption inside one source chunk")
        raw,width,height = safe_png(item.png_base64)
        key = hashlib.sha256(pos.to_bytes(8,"big")+raw).hexdigest()
        figures[pos] = dict(start=pos, chunk_start=chunk["start"], caption=caption, id=key,
                            width=width,height=height,png_base64=base64.b64encode(raw).decode("ascii"))
    return [figures[i] for i in sorted(figures)]


def attach_descriptors(db, sources):
    """Callers pass only keys from their current authorized SQL result."""
    if not sources:
        return
    ids = [citation[2:] for citation in sources]
    sql = ("SELECT chunk_id,figure_id,caption,source_start,width,height FROM knowledge_figures "
           "WHERE chunk_id IN ("+",".join("?" for _ in ids)+") ORDER BY source_start")
    for row in db.execute(sql,ids):
        key = "C-"+row["chunk_id"]
        sources[key].setdefault("figures",[]).append(dict(id=row["figure_id"],caption=row["caption"],
            start=row["source_start"],width=row["width"],height=row["height"],citation=key))


def read_figure(kb,p,citation,figure_id):
    if not re.fullmatch(r"C-[a-f0-9]{24}",citation) or not re.fullmatch(r"[a-f0-9]{64}",figure_id):
        raise ValueError("Invalid figure reference")
    with kb.store.db() as db:
        row = db.execute("SELECT f.caption,f.png_base64 FROM knowledge_figures f JOIN chunks c ON c.id=f.chunk_id "
            "WHERE f.chunk_id=? AND f.figure_id=? AND c.tenant=? AND (c.visibility='tenant' OR c.owner=?) AND "
            + readable(db), (citation[2:],figure_id,p.tenant,p.user)).fetchone()
    if row is None:
        raise KeyError("Figure unavailable")
    return row["caption"], row["png_base64"]
