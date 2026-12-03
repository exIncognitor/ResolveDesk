"""Prefer the requested kind of evidence among the first document's existing retrieval hits."""
import re


TABLE_REQUEST = re.compile(r"表(?:格|中|里)|(?:规格|参数|条件)表|\b(?:in|from|using|consult|according to) (?:the |a )?(?:[\w-]+ ){0,3}table\b", re.I)
IDENTIFIER = re.compile(r"(?<![A-Za-z0-9_])[A-Z][A-Z0-9_/-]{1,}(?![A-Za-z0-9_])")
OPERATION_REQUEST = re.compile(r"如何|怎么|怎样|会发生什么|\b(?:how (?:does|do)|what happens)\b", re.I)
OPERATION = {"operation", "procedure", "操作", "操作步骤", "执行步骤", "办理流程", "处理流程"}


def has_data_row(body, keys):
    for line in body.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 2 or not any(re.search(r"\d", c) for c in cells):
            continue
        if keys.intersection(IDENTIFIER.findall(line)):
            return True
    return False


def prefer_requested_evidence(query, candidates):
    """Return the promoted position; zero preserves the original order.

    Only compare spans from one already-retrieved document and version. Numeric
    table requests require an identifier in the same row. Procedure requests
    can bypass a short section introduction only for a named child procedure.
    """
    if len(candidates) < 2:
        return 0
    first = candidates[0]
    eligible = [(i, item) for i, item in enumerate(candidates[:5])
                if (item["document_id"], item["version"]) == (first["document_id"], first["version"])]
    if TABLE_REQUEST.search(query):
        keys = set(IDENTIFIER.findall(query))
        if keys:
            return next((i for i, item in eligible if has_data_row(item["content"], keys)), 0)
    if OPERATION_REQUEST.search(query):
        lines = [line.strip() for line in first["content"].splitlines() if line.strip()]
        if not (1 <= len(lines) <= 2 and lines[0].startswith("#") and
                (len(lines) == 1 or (len(lines[1]) <= 72 and not re.search(r"[\d|:：]", lines[1])))):
            return 0
        prefix = first["section"] + " / "
        return next((i for i,item in eligible if item["section"].startswith(prefix)
                     and item["section"][len(prefix):].casefold() in OPERATION), 0)
    return 0
