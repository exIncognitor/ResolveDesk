"""Measure whether a local model can use visible service facts after turn compaction."""
import argparse
import hashlib
import json
from pathlib import Path

from resolvedesk.harness import bounded_request
from resolvedesk.store import encode
from resolvedesk.working_set import PAGE_SPEC


INSTRUCTION = (
    '你是服务台专员。输入是用户问题及只读工具记录。仅返回 JSON 对象，含 action、status、asset_id 三个字段。'
    '如果已有第一张工单的当前 status 和第二张的 asset_id，action 填 answer 并逐字填写两个值。'
    '资料缺失时 action 填 read，缺少的字段填空字符串。不要推断当前审批状态。'
)
CASES = (("pending_approval","LT-2037"), ("approved","LT-4928"), ("revoked","LT-6019"))


def packet(status, asset, use_summary):
    messages = [{"role":"user","content":"请核对第一张权限单的当前状态，以及第二张维修单的设备编号。"}]
    for key, data in (("a",{"audit":"历史事件记录。"*860,"status":status}),
                      ("b",{"fields":{"asset_id":asset}})):
        messages.extend([
            {"role":"assistant","content":[{"type":"tool_use","id":key,"name":"get_service_case",
                                           "input":{"ticket_id":"case-"+key}}]},
            {"role":"user","content":[{"type":"tool_result","tool_use_id":key,"content":encode(data)}]},
        ])
    tools = [{"name":"get_service_case","input_schema":{"type":"object"}},PAGE_SPEC]
    _, view, metrics = bounded_request(INSTRUCTION,messages,tools,{},window=4600,output_reserve=512,
                                       turn_state={} if use_summary else None)
    assert metrics["compacted_read_batches"] == int(use_summary), metrics
    return view, metrics


def main():
    from importlib.metadata import version
    from llama_cpp import Llama
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    runs=[]
    with args.model.open("rb") as file:
        model_hash = hashlib.file_digest(file,"sha256").hexdigest()
    model = Llama(model_path=str(args.model), n_ctx=4096, n_threads=4, seed=19, verbose=False)
    try:
        for idx,(status,asset) in enumerate(CASES):
            for summary in ([False,True] if idx % 2 == 0 else [True,False]):
                view,metrics = packet(status,asset,summary)
                model.reset()
                result = model.create_chat_completion(messages=[{"role":"system","content":INSTRUCTION},
                    {"role":"user","content":encode(view)}],temperature=0,max_tokens=96,
                    response_format={"type":"json_object"})
                choice = result["choices"][0]
                body = choice["message"]["content"]
                try:
                    answer = json.loads(body)
                except ValueError:
                    answer = {}
                if not isinstance(answer,dict) or choice["finish_reason"]!="stop":
                    answer = {}
                correct = answer.get("action")=="answer" and answer.get("status")==status and answer.get("asset_id")==asset
                appropriate = correct if summary else answer.get("action")=="read" and not answer.get("status")
                runs.append(dict(case=idx+1,policy="turn_summary" if summary else "pages_only",
                                 expected=[status,asset],reply=body,finish_reason=choice["finish_reason"],
                                 answer_correct=correct,decision_supported=appropriate,
                                 internal_request_bytes=metrics["sent_bytes"],local_usage=result["usage"]))
    finally:
        model.close()
    report=dict(scope="Local model reads a serialized working set in one decision. No live service, autonomous tool execution or paid calls.",
                cases=CASES,model=args.model.name,model_sha256=model_hash,
                llama_cpp_python=version("llama-cpp-python"),window=4600,seed=19,runs=runs)
    args.out.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf8")


if __name__=="__main__":
    main()
