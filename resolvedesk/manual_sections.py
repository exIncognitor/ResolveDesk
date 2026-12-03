"""Page through the section containing a currently readable knowledge citation."""
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
import re
import unicodedata
from pydantic import BaseModel, ConfigDict, Field

from resolvedesk.knowledge_governance import readable


PAGE_CHUNKS = 6
HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
NUMBER = re.compile(r"^(\d+(?:\.\d+)*)(?:\.)?\s+\S")


MAX_CHAPTERS = 4096


class ChapterRange(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    start: int = Field(ge=0)
    end: int = Field(gt=0)


def chapter_ends(raw, chunks, length):
    if not isinstance(raw, list) or len(raw) > MAX_CHAPTERS:
        raise ValueError("Invalid chapter range list")
    if not raw:
        return {}
    _, headings, _ = build_outline(chunks)
    numbered = [h.start for h in headings if h.number]
    next_number = dict(zip(numbered, numbered[1:] + [length]))
    boundaries = {c["start"] for c in chunks} | {length}
    result = {}
    previous = 0
    for row in raw:
        span = ChapterRange.model_validate(row)
        if (span.start < previous or span.start not in next_number or span.end not in boundaries
                or not span.start < span.end <= next_number[span.start]):
            raise ValueError("Chapter must span ordered chunks from one numbered heading")
        result[span.start] = previous = span.end
    return result


@dataclass
class Heading:
    start: int
    level: int
    title: str
    number: tuple
    end: int = 0
    owner: int | None = None
    read_end: int | None = None


def build_outline(rows):
    headings = []
    previous_end = 0
    at_line_start = True
    fenced = False
    for row in rows:
        content = row["content"]
        if row["start"] > previous_end:
            at_line_start = True
        for index, line in enumerate(content.splitlines(keepends=True)):
            if at_line_start:
                if index == 0 and not fenced:
                    heading = HEADING.match(line)
                    if heading and (row["section"]==heading[2] or row["section"].endswith(" / "+heading[2])):
                        num = NUMBER.match(unicodedata.normalize("NFKC", heading[2]))
                        headings.append(Heading(row["start"],len(heading[1]),heading[2],
                                                tuple(num[1].split(".")) if num else ()))
                if line.lstrip().startswith(("```","~~~")):
                    fenced = not fenced
            at_line_start = line.endswith(("\r","\n"))
        previous_end = row["end"]
    # Some PDF exports give every level the same Markdown depth. Require both
    # parent/child numbering and recurring subheadings under different numbers.
    numbers = {(h.level,h.number) for h in headings if h.number}
    flat_levels = {level for level,num in numbers if (level,num[:-1]) in numbers}
    labels = defaultdict(set)
    last_number = {}
    for h in headings:
        last_number = {level:n for level,n in last_number.items() if level <= h.level}
        if h.number:
            last_number[h.level] = h.number
        elif h.level in flat_levels and h.level in last_number:
            labels[h.level,h.title.casefold()].add(last_number[h.level])

    stack = []
    for i,h in enumerate(headings):
        h.end = previous_end
        while stack:
            parent = headings[stack[-1]]
            if parent.level < h.level:
                break
            if parent.level == h.level and h.level in flat_levels and parent.number:
                if len(h.number)>len(parent.number) and h.number[:len(parent.number)]==parent.number:
                    break
                if not h.number and len(labels[h.level,h.title.casefold()]) >= 2:
                    h.owner = stack[-1]
                    break
            headings[stack.pop()].end = h.start
        stack.append(i)
    return [h.start for h in headings], headings, previous_end


def qualify_flat_sections(chunks):
    """Restore missing parent labels for repeated subheadings in flat Markdown exports."""
    if not any(NUMBER.match(unicodedata.normalize("NFKC", chunk["section"])) for chunk in chunks):
        return chunks
    starts, headings, _ = build_outline(chunks)
    for chunk in chunks:
        index = bisect_right(starts, chunk["start"]) - 1
        if index >= 0 and headings[index].owner is not None:
            parent = headings[headings[index].owner]
            chunk["section"] = parent.title + " / " + chunk["section"]
    return chunks


class SectionReader:
    def __init__(self, knowledge):
        self.knowledge = knowledge
        # Cache offsets and headings, without retaining the document body.
        self.outline = lru_cache(maxsize=4)(self._load_outline)

    def _load_outline(self, principal, document, version):
        with self.knowledge.store.db() as db:
            rows = db.execute('SELECT c.start,c."end",c.content,c.section FROM chunks c WHERE '
                "c.tenant=? AND c.document_id=? AND c.version=? AND (c.visibility='tenant' OR c.owner=?) AND "
                + readable(db) + ' ORDER BY c.start', (principal.tenant,document,version,principal.user))
            outline = build_outline(rows)
            ends = {r["start"]: r["end_offset"] for r in db.execute(
                "SELECT c.start,b.end_offset FROM knowledge_chapter_ranges b JOIN chunks c ON c.id=b.chunk_id "
                "WHERE c.tenant=? AND c.document_id=? AND c.version=? AND (c.visibility='tenant' OR c.owner=?) "
                "AND " + readable(db), (principal.tenant, document, version, principal.user))}
            for heading in outline[1]:
                heading.read_end = ends.get(heading.start)
        if not outline[2]:
            raise KeyError("Section unavailable")
        return outline

    def read(self, principal, citation, cursor=None):
        kb = self.knowledge
        anchor = kb.citation(principal, citation)
        doc, version = anchor["document_id"], anchor["version"]
        starts, headings, end = self.outline(principal, doc, version)
        pos = bisect_right(starts, anchor["start"]) - 1
        if pos < 0:
            start, end, title = 0, starts[0] if starts else end, anchor["title"]
        else:
            h = headings[pos]
            if h.owner is not None:
                h = headings[h.owner]
            start, end, title = h.start, h.read_end or h.end, h.title
        offset = start
        if cursor is not None:
            page_start = kb.citation(principal,cursor)
            offset = page_start["start"]
            if (page_start["document_id"],page_start["version"])!=(doc,version) or not start <= offset < end:
                raise KeyError("Section cursor unavailable")
        with kb.store.db() as db:
            rows = db.execute("SELECT id FROM chunks WHERE tenant=? AND document_id=? AND version=? "
                              "AND start>=? AND start<? ORDER BY start LIMIT ?",
                              (principal.tenant,doc,version,offset,end,PAGE_CHUNKS+1))
            keys = ["C-"+r["id"] for r in rows]
        checked = kb.validate_citations(principal,[citation,*keys])
        if not keys or checked.get(citation)!=anchor or any(key not in checked for key in keys):
            raise KeyError("Section changed or unavailable")
        return {"anchor":citation,"document_id":doc,"version":version,"heading":title,
                "start":start,"end":end,"next_cursor":keys[-1] if len(keys)>PAGE_CHUNKS else None,
                "items":[{"citation":key,**checked[key]} for key in keys[:PAGE_CHUNKS]]}
