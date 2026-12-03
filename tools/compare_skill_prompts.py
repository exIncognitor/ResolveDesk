"""Run identical character-budget and role cases against two Python SkillManager implementations."""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import sys

from core import skill_loader


def load_reference(path):
    spec = importlib.util.spec_from_file_location("reference_skill_loader", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def measure(module):
    manager = module.SkillManager(".", max_prompt_chars=140)
    manager._skills = [
        module.Skill("长规范", "", "核准后处理。" * 45 + "审批被拒时终止。", "fixture", agents=["technical"]),
        module.Skill("短规范", "", "保留回执再结束。", "fixture"),
    ]
    rows = []
    for budget, role in [(0, "technical"), (140, "technical"), (1000, None), (1000, "technical")]:
        manager.max_prompt_chars = budget
        prompt = manager.prompt_for("排查设备", role)
        rows.append({"budget_chars": budget, "role": role, "emitted_chars": len(prompt),
                     "within_budget": len(prompt) <= budget, "long_present": "### 长规范" in prompt,
                     "long_condition_present": "审批被拒时终止。" in prompt,
                     "short_complete": "保留回执再结束。" in prompt})
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    result = {}
    for label, module in [("reference", load_reference(args.reference)), ("resolvedesk", skill_loader)]:
        result[label] = {"source_sha256": hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest(),
                         "rows": measure(module)}
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(result, output, ensure_ascii=False, indent=2)
        output.write("\n")
