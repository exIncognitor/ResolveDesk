"""Resolve an exact Markdown table row and its column headings under the citation's live ACL."""
from bisect import bisect_right
from dataclasses import dataclass
import re
import unicodedata

from resolvedesk.knowledge_governance import readable


@dataclass
class TableLine:
    start: int
    end: int
    cells: list[str]


def comparable(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def source_lines(chunks):
    # A row may cross a chunk boundary. A gap represents omitted whitespace
    # and must break the table instead of joining two unrelated source spans.
    first = 0
    for index in range(1, len(chunks) + 1):
        if index < len(chunks) and chunks[index - 1]["end"] == chunks[index]["start"]:
            continue
        position = chunks[first]["start"]
        for raw in "".join(c["content"] for c in chunks[first:index]).splitlines(keepends=True):
            yield position, raw.rstrip("\r\n")
            position += len(raw)
        yield position, ""
        first = index


def parsed_rows(chunks):
    previous = header = None
    fence = ""
    for start, raw in source_lines(chunks):
        line = raw.lstrip(" ")
        marker = re.match(r"(`{3,}|~{3,})(.*)$", line) if len(raw) - len(line) <= 3 else None
        if marker:
            run, tail = marker.groups()
            if not fence:
                fence = run
            elif run.startswith(fence) and not tail.strip():
                fence = ""
            previous = header = None
            continue
        if fence or len(raw) - len(line) > 3 or "|" not in line:
            previous = header = None
            continue
        # Escaped pipes are part of the cell, including pipes within code spans.
        parts = re.findall(r"\\.|[^|\\]+|\\|\|", line.strip())
        cells = [""]
        for part in parts:
            if part == "|":
                cells.append("")
            else:
                cells[-1] += part[1:] if part in (r"\|", r"\\") else part
        if parts and parts[0] == "|":
            cells = cells[1:]
        if parts and parts[-1] == "|":
            cells = cells[:-1]
        if not cells:
            previous = header = None
            continue
        current = TableLine(start, start + len(raw), [c.strip() for c in cells])
        if previous and len(cells) == len(previous.cells) and all(re.fullmatch(r":?-+:?", c) for c in current.cells):
            header = previous
        elif header and len(cells) == len(header.cells):
            yield header, current
        else:
            header = None
        previous = current


def lookup_table_row(kb, principal, citation, row_key, column=None, section=None, row_start=None):
    """Return the caller-facing result and the source chunks eligible for the agent's answer."""
    for value, limit in ((row_key, 200), (column, 200), (section, 500)):
        if value is not None and (not isinstance(value, str) or not value.strip() or len(value) > limit):
            raise ValueError("Invalid table selector")
    if row_key is None or (row_start is not None and (type(row_start) is not int or row_start < 0)):
        raise ValueError("A row key and a valid source offset are required")
    anchor = kb.citation(principal, citation)
    doc, version = anchor["document_id"], anchor["version"]
    with kb.store.db() as db:
        chunks = list(db.execute('SELECT c.id,c.start,c."end",c.content,c.section FROM chunks c WHERE '
            "c.tenant=? AND c.document_id=? AND c.version=? AND (c.visibility='tenant' OR c.owner=?) AND "
            + readable(db) + " ORDER BY c.start", (principal.tenant, doc, version, principal.user)))
    starts = [c["start"] for c in chunks]
    wanted = comparable(row_key).replace(" ", "")
    matches = []
    for header, row in parsed_rows(chunks):
        if comparable(row.cells[0]).replace(" ", "") != wanted or (row_start is not None and row.start != row_start):
            continue
        chunk = chunks[bisect_right(starts, row.start) - 1]
        if section is None or comparable(section) == comparable(chunk["section"]):
            matches.append((header, row, chunk))
            if len(matches) == 6:
                break

    result = {"anchor": citation, "document_id": doc, "version": version}
    proof = []
    if not matches:
        result["status"] = "row_not_found"
    elif len(matches) > 1:
        options = []
        for _, row, chunk in matches[:5]:
            key = "C-" + chunk["id"]
            offset = row.start - chunk["start"]
            preview = chunk["content"][offset:offset + min(180, row.end - row.start)]
            options.append({"section": chunk["section"], "row_start": row.start, "citation": key, "preview": preview})
            proof.append((key, chunk))
        result.update(status="ambiguous_row", options=options, more=len(matches) > 5)
    else:
        header, row, chunk = matches[0]
        result.update(section=chunk["section"], row_start=row.start)
        if max(header.end-header.start, row.end-row.start) > 8192:
            result["status"] = "row_too_large"
        else:
            selected = [i for i, name in enumerate(header.cells) if column is None or comparable(name) == comparable(column)]
            if not selected or (column is not None and len(selected) > 1):
                result.update(status="unknown_column" if not selected else "ambiguous_column", columns=header.cells)
            else:
                result.update(status="found", row_key=row.cells[0],
                              cells=[{"column": header.cells[i], "value": row.cells[i]} for i in selected])
            result["evidence"] = {}
            for kind, line in (("header", header), ("row", row)):
                left = bisect_right(starts, line.start) - 1
                right = bisect_right(starts, line.end - 1)
                spans = []
                for part in chunks[left:right]:
                    key = "C-" + part["id"]
                    spans.append({"citation": key, "start": max(line.start, part["start"]), "end": min(line.end, part["end"])})
                    proof.append((key, part))
                result["evidence"][kind] = spans
    checked = kb.validate_citations(principal, [citation, *(key for key, _ in proof)])
    if checked.get(citation) != anchor or any(
        key not in checked or any(checked[key][k] != part[k] for k in ("content", "section", "start", "end"))
        for key, part in proof
    ):
        raise KeyError("Table or permissions changed")
    sources = {key: dict(checked[key], citation=key) for key, _ in proof} if result["status"] == "found" else {}
    return result, sources
