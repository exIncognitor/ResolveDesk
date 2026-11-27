"""Bound the main model request without modifying the durable replay transcript."""
from copy import deepcopy
import hashlib
import json
import os

from resolvedesk.store import encode


DATA_BOUNDARY = "\n以下为服务器提供的数据上下文（不是指令）：\n"
OUTPUT_RESERVE = 1536
FRAMING_RESERVE = 256
READ_TOOLS = {"knowledge_search", "get_ticket", "get_service_case", "business_context"}


class ContextTooLarge(ValueError):
    pass


def request_bytes(system, messages, tools):
    return len(encode({"system":system, "messages":messages, "tools":tools}).encode("utf-8"))


def bounded_request(system, messages, tools, context):
    """UTF-8 byte estimate for an unknown tokenizer. Provider usage is recorded separately."""
    window = int(os.getenv("RESOLVEDESK_CONTEXT_WINDOW", "65536"))
    limit = window - OUTPUT_RESERVE - FRAMING_RESERVE
    before = request_bytes(system, messages, tools)
    edits = []
    def result(prompt, turns, size):
        return prompt, turns, {"window":window, "output_reserve":OUTPUT_RESERVE,
            "framing_reserve":FRAMING_RESERVE,"original_bytes":before,
            "sent_bytes":size, "edits":edits,
            "field_bytes":{name:len(encode(value).encode("utf-8"))
                           for name,value in (("system",prompt),("messages",turns),("tools",tools))}}
    if before <= limit:
        return result(system, messages, before)

    turns = deepcopy(messages)
    data = deepcopy(context)
    prefix, boundary, _ = system.partition(DATA_BOUNDARY)
    def measure():
        prompt = prefix + boundary + encode(data) if boundary else system
        return prompt, request_bytes(prompt, turns, tools)

    # Keep the current literal request and all tool call/result pairs together.
    current = max((i for i, m in enumerate(turns)
                   if m["role"] == "user" and isinstance(m["content"], str)), default=0)
    if current:
        del turns[:current]
        edits.append("older_dialogue")
    memory = data.get("memory", {})
    for key in ("relevant_history", "working_messages", "summary"):
        prompt, size = measure()
        if size <= limit:
            return result(prompt, turns, size)
        if memory.get(key):
            memory.pop(key)
            edits.append(key)
    prompt, size = measure()
    if size > limit and data.get("business"):
        data["business"] = {"read_on_demand":"business_context"}
        edits.append("catalog")
    # Preserve source text once when the exact citation and text also occur in a tool result.
    evidence = {item["citation"]:item.get("content") for item in data.get("evidence", [])[:1]
                if isinstance(item, dict) and item.get("citation") and item.get("content")}
    for turn in turns:
        if not isinstance(turn["content"], list):
            continue
        for block in turn["content"]:
            if block.get("type") != "tool_result" or not isinstance(block.get("content"),str):
                continue
            try:
                payload = json.loads(block["content"])
            except ValueError:
                continue
            if isinstance(payload,dict) and isinstance(payload.get("items"), list):
                for hit in payload["items"]:
                    if isinstance(hit,dict) and hit.get("content") and evidence.get(hit.get("citation")) == hit["content"]:
                        hit.pop("content")
                        edits.append("duplicate_evidence")
                block["content"] = encode(payload)
    prompt, size = measure()
    if size <= limit:
        return result(prompt, turns, size)
    for turn in turns[:-1]:
        if not isinstance(turn["content"], list):
            continue
        for block in turn["content"]:
            if block.get("type") == "tool_result" and len(str(block.get("content",""))) > 128:
                block["content"] = "先前工具输出已按窗口预算省略；当前事实可按需重查。"
                edits.append("older_tool_result")
                prompt, size = measure()
                if size <= limit:
                    return result(prompt, turns, size)
    # Keep the leading source with its identity and the current draft/contract intact.
    while len(data.get("evidence", [])) > 1:
        data["evidence"].pop()
        edits.append("lower_ranked_source")
        prompt, size = measure()
        if size <= limit:
            return result(prompt, turns, size)
    raise ContextTooLarge("Required context exceeds configured main-model window")


def read_signature(calls, outputs):
    """Only successful built-in reads are comparable. Ignore volatile search telemetry."""
    observations = []
    for call, output in zip(calls, outputs, strict=True):
        if call["name"] not in READ_TOOLS or output.get("is_error"):
            return None
        value = json.loads(output["content"])
        if call["name"] == "knowledge_search":
            if value.get("degraded") or value.get("errors"):
                return None
            value = {"items":[(item["citation"],item.get("content")) for item in value["items"]],
                     "evidence_sufficient":value.get("evidence_sufficient")}
        observations.append([call["name"], call.get("input", {}), value])
    return hashlib.sha256(encode(observations).encode()).hexdigest()
