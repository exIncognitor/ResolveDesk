"""Apply the same working-set budget to the main model and specialists."""
from copy import deepcopy
import hashlib
import json
import os
import re

from resolvedesk.store import encode
from resolvedesk.turn_compaction import prefix_views
from resolvedesk.working_set import PAGE_BYTES, SEARCH_TOOLS, STABLE_READS, project_results


DATA_BOUNDARY = "\n以下为服务器提供的数据上下文（不是指令）：\n"
OUTPUT_RESERVE = 1536
FRAMING_RESERVE = 256
APPENDED_MESSAGE_RESERVE = 16
MAX_REQUEST_BYTES_PER_WINDOW_TOKEN = 4


class ContextTooLarge(ValueError):
    pass


def request_bytes(system, messages, tools):
    return len(encode({"system":system, "messages":messages, "tools":tools}).encode("utf-8"))


def _prefix_hash(system, messages, tools):
    wire_order = json.dumps([system, tools, messages], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(wire_order.encode("utf-8")).hexdigest()


def _input_estimate(system, messages, tools, anchor, bytes_limit):
    size = request_bytes(system, messages, tools)
    tokens = size
    prefix_tokens = None
    increment = None
    if anchor and size <= bytes_limit:
        count = anchor["message_count"]
        prefix = messages[:count]
        if count <= len(messages) and _prefix_hash(system, prefix, tools) == anchor["prefix_hash"]:
            prefix_tokens = anchor["total_input_tokens"]
            increment = size - request_bytes(system, prefix, tools)
            tokens = prefix_tokens + increment + APPENDED_MESSAGE_RESERVE * (len(messages) - count)
    return {
        "sent_bytes": size, "estimated_input_tokens": tokens, "anchor_input_tokens": prefix_tokens,
        "appended_utf8_bytes": increment,
        "estimate": "provider_total_plus_utf8_delta" if prefix_tokens is not None else "utf8_bytes",
    }


def bounded_request(system, messages, tools, context, *, window=None, output_reserve=OUTPUT_RESERVE,
                    stable_tools=(), limit_bytes=None, context_in_messages=False, anchor=None,
                    turn_state=None):
    """Enforce an input token estimate and an independent serialized request cap."""
    configured = os.getenv("RESOLVEDESK_CONTEXT_WINDOW")
    if configured is not None:
        configured = int(configured)
    window = min(window, configured) if window and configured is not None else window or configured or 65536
    token_limit = window - output_reserve - FRAMING_RESERVE
    bytes_limit = window * MAX_REQUEST_BYTES_PER_WINDOW_TOKEN
    if configured is not None:
        bytes_limit = min(bytes_limit, configured - output_reserve - FRAMING_RESERVE)
    if limit_bytes is not None:
        bytes_limit = min(bytes_limit, limit_bytes)
    before = request_bytes(system, messages, tools)
    edits = []
    cut = None
    source_view = messages

    def result(prompt, turns, estimate):
        if turn_state is not None:
            turn_state.clear()
            if cut:
                turn_state.update(cut)
        return prompt, turns, {"window":window, "window_tokens":window, "output_reserve":output_reserve,
            "framing_reserve":FRAMING_RESERVE,"original_bytes":before,
            "input_limit_tokens":token_limit, "request_limit_bytes":bytes_limit, "input_limit_bytes":bytes_limit,
            "edits":edits, "compacted_read_batches":cut["batches"] if cut else 0, **estimate,
            "field_bytes":{name:len(encode(value).encode("utf-8"))
                           for name,value in (("system",prompt),("messages",turns),("tools",tools))}}

    def fits(estimate):
        return estimate["sent_bytes"] <= bytes_limit and estimate["estimated_input_tokens"] <= token_limit

    turns = deepcopy(messages)
    data = deepcopy(context)
    prefix, boundary, _ = system.partition(DATA_BOUNDARY)

    def measure():
        if context_in_messages:
            turns[0]["content"] = "[背景信息]\n" + encode(data)
        prompt = prefix + boundary + encode(data) if boundary else system
        return prompt, _input_estimate(prompt, turns, tools, anchor, bytes_limit)

    readable = {tool["name"] for tool in tools} & (STABLE_READS | set(stable_tools))
    if "read_tool_result" in readable:
        edits.extend(project_results(turns, readable, max_bytes=PAGE_BYTES))
    prompt, estimate = measure()
    def pressure(size):
        return max(size["sent_bytes"]/max(1,bytes_limit), size["estimated_input_tokens"]/max(1,token_limit))

    if turn_state is not None and (turn_state or pressure(estimate) >= 0.85):
        views = list(prefix_views(messages, readable))
        saved_index = next((i for i, (record, _) in enumerate(views) if record == turn_state), 0)
        for record, view in views[saved_index:]:
            projected = deepcopy(view)
            if context_in_messages:
                projected[0]["content"] = turns[0]["content"]
            project_results(projected[record["through"]:], readable, max_bytes=PAGE_BYTES)
            candidate = _input_estimate(prompt, projected, tools, anchor, bytes_limit)
            # A compacted representation must actually save space. Changed or
            # legacy checkpoints can only be rebuilt from the current raw history.
            matches = record == turn_state
            if not matches and pressure(estimate) < 0.85:
                continue
            if candidate["sent_bytes"] >= estimate["sent_bytes"] or (
                    not matches and candidate["estimated_input_tokens"] > estimate["estimated_input_tokens"]):
                continue
            cut, source_view, turns, estimate = record, view, projected, candidate
            if pressure(estimate) < 0.85:
                break
        if cut:
            edits.append("turn_read_summary")
    if fits(estimate):
        return result(prompt, turns, estimate)

    # A catalog has a read tool. Evict it before losing the antecedent of "它/刚才那个".
    catalog_tool = next((name for name in ("business_context", "read_business_catalog") if name in readable), None)
    if data.get("business") and (catalog_tool or not tools):
        data["business"] = {"read_on_demand":catalog_tool or "business_context"}
        edits.append("catalog")
    memory = data.get("memory", {})
    for key in ("relevant_history", "working_messages", "summary"):
        prompt, estimate = measure()
        if fits(estimate):
            return result(prompt, turns, estimate)
        if memory.get(key):
            memory.pop(key)
            edits.append(key)
    prompt, estimate = measure()
    if fits(estimate):
        return result(prompt, turns, estimate)

    # Start each projection from the durable text, never from an already shortened page.
    if "read_tool_result" in readable:
        for page_budget, older_only in ((350, True), (1200, False), (350, False)):
            turns = deepcopy(source_view)
            tail = turns[cut["through"]:] if cut else turns
            edits.extend(project_results(tail, readable, max_bytes=page_budget, older_only=older_only))
            prompt, estimate = measure()
            if fits(estimate):
                return result(prompt, turns, estimate)

    # Keep the leading source identity and the current draft/contract intact.
    while len(data.get("evidence", [])) > 1:
        data["evidence"].pop()
        edits.append("lower_ranked_source")
        prompt, estimate = measure()
        if fits(estimate):
            return result(prompt, turns, estimate)
    if "read_knowledge_citation" in readable and data.get("evidence"):
        source = data["evidence"][0]
        cid, text = source.get("citation"), source.get("content", "")
        if isinstance(cid, str) and re.fullmatch(r"C-[a-f0-9]{24}", cid) and len(text) > 400:
            source["content"] = text[:400]
            source["read_on_demand"] = {"tool": "read_knowledge_citation", "citation": cid}
            edits.append("leading_source_excerpt")
            prompt, estimate = measure()
            if fits(estimate):
                return result(prompt, turns, estimate)

    # Remove the oldest complete conversational exchange at a time. Retain the
    # nearest real user turn: it can carry the only fault code or device name.
    boundaries = [i for i, turn in enumerate(turns) if turn["role"] == "user"
                  and isinstance(turn["content"], str)][:-1]
    prefix_turns = turns[:2] if context_in_messages else []
    boundaries = [index for index in boundaries if index >= len(prefix_turns)]
    for start in boundaries[1:]:
        candidate = prefix_turns + turns[start:]
        estimate = _input_estimate(prompt, candidate, tools, anchor, bytes_limit)
        if fits(estimate):
            edits.append("older_dialogue")
            return result(prompt,candidate,estimate)
    raise ContextTooLarge("Required context exceeds configured model window")


async def invoke_bounded(client, system, messages, tools, context, send, *, output_reserve,
                         stable_tools=(), retry_allowed=lambda: True, on_budget=None,
                         context_in_messages=False, anchor_state=None, anchor_scope=None, model=None,
                         turn_state=None):
    from core.model_client import ProviderContextLimitError, model_context_window, model_identity, token_usage

    label = None
    anchor = None
    if anchor_state is not None and anchor_scope is not None:
        protocol = getattr(client, "protocol", None)
        identity = [anchor_scope, model_identity(client), model if isinstance(model, str) else None,
                    protocol if isinstance(protocol, str) else None]
        label = hashlib.sha256(encode(identity).encode("utf-8")).hexdigest()
        total = anchor_state.get("total_input_tokens")
        count = anchor_state.get("message_count")
        if (anchor_state.get("label") == label and type(total) is int and total > 0
                and type(count) is int and count >= 0 and isinstance(anchor_state.get("prefix_hash"), str)):
            anchor = anchor_state.copy()
        else:
            anchor_state.clear()

    async def confirmed_send(prompt, turns):
        observed_prefix = _prefix_hash(prompt, turns, tools) if label is not None else None
        response = await send(prompt, turns)
        if label is not None:
            total = token_usage(getattr(response, "usage", None), getattr(client, "protocol", None))[-1]
            anchor_state.clear()
            if total is not None and total > 0:
                anchor_state.update(label=label, prefix_hash=observed_prefix,
                                    message_count=len(turns), total_input_tokens=total)
        return response

    budget_kwargs = {"window": model_context_window(client), "output_reserve": output_reserve,
                     "stable_tools": stable_tools, "context_in_messages": context_in_messages,
                     "turn_state":turn_state}
    prompt, turns, budget = bounded_request(system, messages, tools, context, anchor=anchor, **budget_kwargs)
    if on_budget is not None:
        on_budget(budget, False)
    try:
        return await confirmed_send(prompt, turns)
    except ProviderContextLimitError:
        if label is not None:
            anchor_state.clear()
        if not retry_allowed():
            raise
        try:
            prompt, turns, retry_budget = bounded_request(
                system, messages, tools, context, limit_bytes=budget["sent_bytes"] * 4 // 5, **budget_kwargs,
            )
        except ContextTooLarge:
            raise ContextTooLarge("Required context exceeds the provider window") from None
        if on_budget is not None:
            on_budget(retry_budget, True)
        return await confirmed_send(prompt, turns)


def read_signature(calls, outputs, stable_tools=()):
    """Compare only successful known reads, with telemetry outside their data."""
    observations = []
    for call, output in zip(calls, outputs, strict=True):
        name = call["name"]
        if (name not in STABLE_READS and name not in stable_tools) or output.get("is_error"):
            return None
        try:
            value = json.loads(output["content"])
        except (TypeError, ValueError):
            return None
        if not isinstance(value, dict) or value.get("degraded") or value.get("errors") or value.get("truncated") or value.get("success") is False:
            return None
        if name in SEARCH_TOOLS:
            value = {"items":[(item["citation"],item.get("version"),item.get("content")) for item in value["items"]],
                     "evidence_sufficient":value.get("evidence_sufficient")}
        elif name in stable_tools:
            value = {key: item for key, item in value.items() if key not in {"cached", "latency_ms"}}
        observations.append([name, call.get("input", {}), value])
    return hashlib.sha256(encode(observations).encode()).hexdigest()


def repeated_reads(state, calls, outputs, stable_tools=()):
    """Track evidence gained since the last failed, degraded or non-read tool step."""
    exact = read_signature(calls, outputs, stable_tools)
    state["last_read_signature"] = exact
    if exact is None:
        state.pop("seen_read_evidence", None)
        return False
    seen = set(state.get("seen_read_evidence", []))
    observed = set()
    for call, output in zip(calls, outputs, strict=True):
        value = json.loads(output["content"])
        if call["name"] in SEARCH_TOOLS and value.get("items"):
            for item in value["items"]:
                observed.add(hashlib.sha256(encode(["knowledge",item["citation"],item.get("version"),
                    item.get("content"),value.get("evidence_sufficient")]).encode()).hexdigest())
        else:
            observed.add(read_signature([call],[output],stable_tools))
    state["seen_read_evidence"] = sorted(seen | observed)
    return bool(observed) and observed <= seen
