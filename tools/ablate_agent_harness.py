"""Run the identical synthetic scenarios with four cumulative runtime configurations."""
import argparse
import asyncio
from contextlib import ExitStack
import importlib.util
import json
from pathlib import Path
from unittest.mock import patch

from resolvedesk import agent
from tools import evaluate_agent_harness as suite


def baseline_class(root, filename, symbol):
    path = root / "resolvedesk" / (filename + ".py")
    spec = importlib.util.spec_from_file_location("baseline_" + filename,path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return getattr(module,symbol)


async def compare(root):
    old_agent = baseline_class(root,"agent","DeskAgent")
    old_memory = baseline_class(root,"memory","ScopedMemory")
    arms = {}
    for mode in ("baseline","context","context_loop","context_loop_memory"):
        with ExitStack() as changes:
            if mode == "baseline":
                changes.enter_context(patch.object(suite,"DeskAgent",old_agent))
            if mode != "context_loop_memory":
                changes.enter_context(patch.object(suite,"ScopedMemory",old_memory))
            if mode == "context":
                changes.enter_context(patch.object(agent,"repeated_reads",return_value=False))
            arms[mode] = await suite.evaluate()
    return {"method":"Same eight controlled scenarios; class-level ablation using the specified baseline checkout.",
            "arms":arms}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline-checkout",required=True,type=Path)
    parser.add_argument("--out",required=True,type=Path)
    args = parser.parse_args()
    report = asyncio.run(compare(args.baseline_checkout))
    args.out.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8",newline="\n")
    for name, result in report["arms"].items():
        print(name,result["passed"],"/",result["total"])
