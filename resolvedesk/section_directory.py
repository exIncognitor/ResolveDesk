"""Browse a published manual's headings without depending on semantic retrieval."""
import re
import unicodedata

from resolvedesk.knowledge_governance import readable


def normalized(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


_SYMBOL = r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+"
_CODE = r"(?:[0-9]{1,10}|0[xX][0-9a-fA-F]{1,8})"
_CODE_FIRST = re.compile(rf"\(({_CODE})\)\s+({_SYMBOL})")
_NAME_FIRST = re.compile(rf"({_SYMBOL})\s+\(({_CODE})\)")
_BIT_FIELD = re.compile(r"Bits?\s+\d+(?::\d+)?\s+([A-Z][A-Z0-9_]+):?")
_CODE_QUERY = re.compile(rf"(?:错误码|结果码|error code|result code)\s*[:：]?\s*({_CODE})", re.I)


def explicit_code(query):
    value = unicodedata.normalize("NFKC", query).strip()
    return bool(re.fullmatch(_SYMBOL, value.upper()) or _CODE_QUERY.fullmatch(value))


def reference_aliases(title):
    """Only parse a complete definition heading. A code mentioned in prose has no alias."""
    title = " ".join(unicodedata.normalize("NFKC", title).replace("\\_", "_").split())
    left = _CODE_FIRST.fullmatch(title)
    right = _NAME_FIRST.fullmatch(title)
    if left or right:
        number, symbol = left.groups() if left else right.groups()[::-1]
        return {("code", number.casefold()), ("name", symbol.casefold())}
    field = _BIT_FIELD.fullmatch(title)
    return {("name", field[1].casefold())} if field else set()


def section_directory(kb, principal, document_id, heading=None, offset=0, version=None):
    if not isinstance(document_id, str) or not document_id.strip() or len(document_id) > 100:
        raise ValueError("Invalid document")
    if heading is not None and (not isinstance(heading, str) or not heading.strip() or len(heading) > 500):
        raise ValueError("Invalid heading selector")
    if type(offset) is not int or offset < 0 or (offset and version is None):
        raise ValueError("Continue from a versioned directory page")
    if version is not None and (not isinstance(version, str) or not re.fullmatch(r"[0-9a-f]{16}", version)):
        raise ValueError("Invalid document version")
    params = (principal.tenant, document_id, principal.user)
    with kb.store.db() as db:
        scope = (" FROM chunks c JOIN knowledge_documents d ON d.tenant=c.tenant AND d.document_id=c.document_id "
                 "AND d.version=c.version WHERE c.tenant=? AND c.document_id=? "
                 "AND (c.visibility='tenant' OR c.owner=?) AND " + readable(db))
        first = db.execute("SELECT c.version,c.start,c.id" + scope + " ORDER BY c.start LIMIT 1", params).fetchone()
    if not first or (version is not None and first["version"] != version):
        raise KeyError("Document unavailable or changed")
    version = first["version"]
    _, headings, _ = kb.sections.outline(principal, document_id, version)
    selector = normalized(heading) if heading is not None else None
    if selector:
        number = re.fullmatch(r"(?:第\s*([0-9]+(?:\.[0-9]+)*)\s*[章节]|§\s*([0-9]+(?:\.[0-9]+)*))", selector)
        if number:
            selector = number[1] or number[2]
    code = _CODE_QUERY.fullmatch(selector) if selector else None
    alias = ("code", code[1].casefold()) if code else ("name", selector)
    parents, items = [], []
    total = 0
    for h in headings:
        while parents and parents[-1].end <= h.start:
            parents.pop()
        path = " / ".join(node.title for node in [*parents, h])
        parents.append(h)
        if selector is not None:
            name = re.sub(r"^\d+(?:\.\d+)*\.?\s+", "", h.title)
            if (selector not in {normalized(h.title), normalized(name), normalized(path), ".".join(h.number)}
                    and alias not in reference_aliases(h.title)):
                continue
        if offset <= total < offset + 20:
            items.append({"title": h.title, "path": path, "start": h.start,
                          "opens_heading": headings[h.owner].title if h.owner is not None else h.title})
        total += 1
    # Recheck the current publication even for empty matches or cached outlines.
    # Return only headings whose exact version and source offsets remain readable.
    starts = sorted({first["start"], *(item["start"] for item in items)})
    with kb.store.db() as db:
        placeholders = ",".join("?" for _ in starts)
        rows = db.execute("SELECT c.start,c.id" + scope + f" AND c.version=? AND c.start IN ({placeholders})",
                          (*params, version, *starts))
        ids = {row["start"]: row["id"] for row in rows}
    if len(ids) != len(starts) or ids.get(first["start"]) != first["id"]:
        raise KeyError("Document unavailable or changed")
    for item in items:
        item["citation"] = "C-" + ids[item["start"]]
    return {"document_id": document_id, "version": version, "items": items, "total": total,
            "next_offset": offset + len(items) if offset + len(items) < total else None}


def lookup_definition(kb, principal, document_id, query, top_k):
    """Resolve a literal in the selected manual, retaining ambiguity and source authorization."""
    try:
        page = section_directory(kb, principal, document_id, query)
    except KeyError:
        return None
    if not page["total"]:
        return None
    selected = page["items"][:top_k]
    current = kb.validate_citations(principal, [item["citation"] for item in selected])
    hits = []
    for item in selected:
        citation = item["citation"]
        span = current.get(citation)
        if (not span or (span["document_id"], span["version"], span["start"]) !=
                (document_id, page["version"], item["start"])):
            return None
        hits.append(dict(span, citation=citation, channel_ranks={"directory":len(hits)+1},
                         bm25=None, cosine=None, score=None))
    return {"items":hits, "effective_mode":"definition_directory", "mode":"hybrid",
            "definition_matches":page["total"], "candidate_count":page["total"], "degraded":False, "errors":[],
            "evidence_sufficient":page["total"] == 1 and bool(hits[0]["content"].partition("\n")[2].strip())}
