"""Position-addressed views of successful, scoped, read-only tool results."""
from __future__ import annotations

import asyncio
import hashlib
import json

from resolvedesk.store import encode


PAGE_TOOL = "read_tool_result"
PAGE_BYTES = 2800
SEARCH_TOOLS = {"knowledge_search", "search_knowledge_base"}
KNOWLEDGE_TOOLS = SEARCH_TOOLS | {"read_knowledge_citation", "lookup_table_row", "find_manual_sections"}
BUSINESS_TOOLS = {
    "business_context", "read_business_catalog", "get_ticket", "get_service_case",
    "check_license_request", "read_owned_asset",
}
STABLE_READS = KNOWLEDGE_TOOLS | BUSINESS_TOOLS | {
    PAGE_TOOL, "collect_request_fields", "inspect_request_context",
}
PAGE_SPEC = {
    "name": PAGE_TOOL,
    "description": (
        "按工具结果中的 tool_use_id、version 和 next_offset 读取该结果的下一段。"
        "offset 是 Unicode 字符位置，可直接跳到中间；只读当前轮有权限的结果。"
        "知道日志中的错误码或字段名时，传 find 从 offset 起定位字面原文。"
        "catalog/知识目录如果返回原生游标，优先使用原工具继续分页。"
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "tool_use_id": {"type": "string", "minLength": 1, "maxLength": 200},
            "version": {"type": "string", "pattern": "^[0-9a-f]{16}$"},
            "offset": {"type": "integer", "minimum": 0},
            "find": {"type": "string", "minLength": 1, "maxLength": 128},
        },
        "required": ["tool_use_id", "version", "offset"],
        "additionalProperties": False,
    },
}


def byte_length(value: str) -> int:
    return len(value.encode("utf-8"))


def result_version(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]


def is_external(name: str) -> bool:
    return name.startswith("mcp_")


def tool_results(messages):
    """Index complete pairs, excluding in-flight calls and ordinary user text."""
    calls = {}
    indexed = []
    for turn in messages:
        blocks = turn.get("content")
        if not isinstance(blocks, list):
            continue
        if turn["role"] == "assistant":
            calls = {block.get("id"): block for block in blocks if block.get("type") == "tool_use"}
        elif turn["role"] == "user":
            for block in blocks:
                key = block.get("tool_use_id")
                if block.get("type") == "tool_result" and key in calls:
                    indexed.append((calls[key], block))
            calls = {}
    return indexed


def require_result(messages, args, readable):
    for call, output in reversed(tool_results(messages)):
        if call["id"] != args["tool_use_id"] or output.get("is_error") or call["name"] not in readable or call["name"] == PAGE_TOOL:
            continue
        content = output.get("content")
        if isinstance(content, str) and result_version(content) == args["version"]:
            return call, content
    raise ValueError("该工具结果或版本不可重读，请重新使用原查询工具。")


def withheld_after_resume(messages):
    """Discard live observations without changing durable messages or their pairing."""
    results = tool_results(messages)
    volatile = {call["id"] for call, _ in results
                if call["name"] in BUSINESS_TOOLS or is_external(call["name"])}
    return volatile | {call["id"] for call, _ in results
                       if call["name"] == PAGE_TOOL and call.get("input", {}).get("tool_use_id") in volatile}


def referenced_citations(call, content):
    """Read references from recognized knowledge tool structures."""
    payload = json.loads(content)
    citations = set()

    def collect(value):
        if isinstance(value, dict):
            citation = value.get("citation")
            if isinstance(citation, str):
                citations.add(citation)
            for key in ("items", "evidence", "candidates", "matches", "rows", "definitions", "sections"):
                collect(value.get(key))
        elif isinstance(value, list):
            for entry in value:
                collect(entry)

    collect(payload)
    original = call.get("input", {}).get("citation")
    if isinstance(original, str):
        citations.add(original)
    return citations


class SourceSnapshotChanged(RuntimeError):
    """Previously read knowledge is no longer the same authorized version."""


async def validate_source_snapshot(knowledge, principal, sources):
    snapshot = dict(sources)
    current = await asyncio.to_thread(knowledge.validate_citations, principal, list(snapshot))
    if len(current) != len(snapshot) or any(
        snapshot[cid].get(key) != value for cid, item in current.items() for key, value in item.items()
    ):
        raise SourceSnapshotChanged("Knowledge authorization or version changed")


def result_page(call, content, *, offset=0, find=None, max_bytes=PAGE_BYTES, metadata_only=False):
    """Slice serialized JSON at Unicode boundaries and account for JSON escaping."""
    total = len(content)
    if offset >= total and (offset or total):
        raise ValueError("读取位置超出工具结果。")
    if find is not None:
        match = content.find(find, offset)
        if match < 0:
            raise ValueError("本次查询结果中没有找到指定原文。")
        offset = max(offset, match - 32)
    page = {
        "tool_use_id": call["id"], "tool_name": call["name"], "version": result_version(content),
        "offset": offset, "total_chars": total, "next_offset": total if total else None,
        "content_page": "",
    }
    if metadata_only:
        page["next_offset"] = offset if offset < total else None
        return page
    page = _fit_page(page, content[offset:offset + max_bytes], max_bytes)
    if not page["content_page"] and offset < total:
        raise ValueError("工具结果分页预算不足。")
    return page


def _fit_page(page, snippet, max_bytes):
    offset, total = page["offset"], page["total_chars"]
    best = page | {"content_page": "", "next_offset": offset if offset < total else None}
    # Bound the character search using the byte budget. The encoded outer string
    # is counted because the Messages tool protocol carries the inner JSON as text.
    low, high = 0, min(len(snippet), max_bytes)
    while low <= high:
        length = (low + high) // 2
        end = offset + length
        candidate = page | {"content_page": snippet[:length], "next_offset": end if end < total else None}
        if byte_length(encode(encode(candidate))) <= max_bytes:
            best = candidate
            low = length + 1
        else:
            high = length - 1
    return best


def project_results(messages, readable, *, max_bytes=PAGE_BYTES, older_only=False):
    """Replace only the content of result blocks, preserving request pairing."""
    edited = []
    latest = messages[-1]["content"] if messages and messages[-1]["role"] == "user" else ()
    latest = {id(block) for block in latest} if isinstance(latest, list) else set()
    for call, output in tool_results(messages):
        cap = PAGE_BYTES if older_only and id(output) in latest else max_bytes
        content = output.get("content")
        if (call["name"] in readable and not output.get("is_error")
                and isinstance(content, str) and byte_length(encode(content)) > cap):
            if call["name"] == PAGE_TOOL:
                page = json.loads(content)
                if "content_page" not in page:
                    continue
                # Page descriptors keep the original locator. Users can revisit
                # this range even after the prior page text leaves the window.
                if cap == PAGE_BYTES:
                    continue
                snippet = page["content_page"] if id(output) in latest or cap >= 600 else ""
                page = _fit_page(page, snippet, cap)
            else:
                page = result_page(call, content, max_bytes=cap, metadata_only=cap < 600)
            output["content"] = encode(page)
            edited.append("read_result_page")
    return edited
