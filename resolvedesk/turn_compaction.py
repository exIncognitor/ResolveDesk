"""Extract a resumable view of completed reads without changing their original receipts."""
import hashlib
import json

from resolvedesk.store import encode
from resolvedesk.working_set import PAGE_BYTES, PAGE_TOOL, project_results, result_version


_FIELDS = (
    "status", "state", "error_code", "code", "reason", "missing", "checked", "ruled_out",
    "next_step", "priority", "workflow", "resource_id", "asset_id", "ticket_id",
    "access_level", "duration_days", "citation", "document_id", "version", "title",
    "evidence_sufficient", "degraded", "warnings", "success", "truncated",
    "allowed_actions", "product", "kind", "valid", "assignee",
)


def _facts(value):
    """Bound work and keep field paths so a nested, conditional status retains its subject."""
    fields = {}
    def visit(node, path, depth):
        if len(fields) >= 12 or depth > 3:
            return
        if isinstance(node, dict):
            for key in _FIELDS:
                if key in node and len(fields) < 12:
                    item = node[key]
                    if isinstance(item, (str, int, bool)) and len(str(item)) <= 160:
                        fields[path + key] = item
                    elif isinstance(item, list) and len(item) <= 4 and all(
                        isinstance(x, str) and len(x) <= 48 for x in item
                    ):
                        fields[path + key] = item
            for key in ("fields", "license", "case", "ticket", "items", "evidence", "structured", "data"):
                if key in node:
                    visit(node[key], path + key + ".", depth + 1)
        elif isinstance(node, list):
            for index, item in enumerate(node[:3]):
                visit(item, path + str(index) + ".", depth + 1)
    visit(value, "", 0)
    return fields


def _paired_ids(pair):
    action, result = pair
    blocks, outputs = action.get("content"), result.get("content")
    if (action.get("role") != "assistant" or result.get("role") != "user" or
            not isinstance(blocks, list) or not isinstance(outputs, list)):
        return None
    if not all(isinstance(block, dict) for block in [*blocks, *outputs]):
        return None
    calls = [block for block in blocks if block.get("type") == "tool_use"]
    ids = [call.get("id") for call in calls]
    if not ids or not all(isinstance(i, str) and i for i in ids) or len(set(ids)) != len(ids):
        return None
    if not all(isinstance(call.get("name"), str) for call in calls):
        return None
    if any(block.get("type") != "tool_result" for block in outputs):
        return None
    return ids if ids == [block.get("tool_use_id") for block in outputs] else None


def _read_batch(pair, readable):
    if not _paired_ids(pair):
        return None
    action, result = pair
    outputs = result["content"]
    calls = [block for block in action["content"] if block.get("type") == "tool_use"]
    paged = dict(result, content=[dict(block) for block in outputs])
    project_results([action, paged], readable, max_bytes=PAGE_BYTES)
    summaries = []
    for call, output, fallback in zip(calls, outputs, paged["content"]):
        if (call["name"] not in readable or output.get("type") != "tool_result"
                or call.get("id") != output.get("tool_use_id") or output.get("is_error")):
            return None
        raw = output.get("content")
        if not isinstance(raw, str):
            return None
        try:
            value = json.loads(raw)
        except ValueError:
            return None
        if not isinstance(value, dict) or value.get("degraded") or value.get("truncated") or value.get("errors") or value.get("success") is False:
            return None
        # An intact result can answer questions about any of its fields. Cutting it
        # to a whitelist would make a currently visible detail require another call.
        if fallback["content"] == raw:
            summaries.append(fallback)
            continue
        locator = {"tool_use_id": call["id"], "version": result_version(raw), "offset": 0}
        summary = {"observed_fields": _facts(value), "read_tool_result": locator}
        # Preserve a short verbatim source line, never infer a diagnosis from a tool name.
        excerpt = value.get("content_page", value.get("content"))
        if isinstance(excerpt, str) and excerpt:
            summary["excerpt"] = excerpt[:180]
        evidence = []
        if isinstance(value.get("items"), list):
            for item in value["items"][:2]:
                if isinstance(item, dict) and isinstance(item.get("citation"), str) and len(item["citation"]) <= 100:
                    if isinstance(item.get("content"), str):
                        evidence.append({"citation":item["citation"], "excerpt":item["content"][:160]})
        if evidence:
            summary["evidence"] = evidence
        if not summary["observed_fields"] and not evidence and "excerpt" not in summary:
            summaries.append(fallback)
            continue
        compact = encode(summary)
        summaries.append(dict(output, content=compact)
                         if len(compact.encode()) < len(fallback["content"].encode()) else fallback)
    # Preserve the model's full plan/arguments and the provider's call/result pairing.
    return [action, dict(result, content=summaries)]


def prefix_views(messages, readable):
    """Never cross the current employee message or split the latest call/result batch."""
    if PAGE_TOOL not in readable:
        return
    start = next((i+1 for i in range(len(messages)-1, -1, -1)
                  if messages[i]["role"]=="user" and isinstance(messages[i]["content"],str)), len(messages))
    closed = []
    for index in range(start, len(messages)-3, 2):
        old = messages[index:index+2]
        short = _read_batch(old, readable)
        if short is None:
            return
        closed.extend(short)
        end = index+2
        next_ids = _paired_ids(messages[end:end + 2])
        if not next_ids:
            return
        # Bind both boundary and preceding employee history. No summary text is trusted on replay.
        record = {"version":1, "through":end, "batches":len(closed)//2,
                  "prefix_sha256":hashlib.sha256(encode(messages[:end]).encode()).hexdigest(),
                  "first_kept_tool_ids":next_ids}
        yield record, messages[:start] + closed + messages[end:]
