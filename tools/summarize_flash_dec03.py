"""Summarize immutable per-case Flash results. Paired tests and case success use distinct denominators."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
from statistics import median


def rows(folder):
    if folder.is_file():
        packed = json.loads(folder.read_bytes())
        manifest, data = packed["manifest"], packed["results"]
    else:
        manifest = json.loads((folder / "manifest.json").read_bytes())
        data = [json.loads(p.read_bytes()) for p in sorted(folder.glob("[0-9]*.json"))]
    expected = {tuple(v) for v in manifest["units"]}
    observed = {(v["suite"],v["id"],v["condition"]) for v in data}
    if observed != expected or len(observed) != len(data):
        raise ValueError("Incomplete or duplicate case results in " + str(folder))
    return data


def usage(values):
    fields = ("completed_calls","failed_or_cancelled_calls","input_tokens","output_tokens","usage_unavailable_calls")
    return {field:sum(v.get(field,0) for v in values) for field in fields}


def rag_stats(data):
    comparison = Counter()
    by_arm = defaultdict(Counter)
    by_expected = defaultdict(lambda:defaultdict(Counter))
    examples = defaultdict(list)
    timings = defaultdict(list)
    calls = defaultdict(list)
    for row in data:
        key = row["suite"] + "/" + row["id"]
        arms = {a["arm"]:a for a in row.get("arms",[])}
        if len(arms)!=2:
            comparison["pair_setup_errors"] += 1
            continue
        clean = True
        for label, arm in arms.items():
            counts = by_arm[label]
            actions = arm.get("steps",[])
            passed = arm["passed"]
            counts["requested"] += 1
            counts["passed"] += int(passed)
            by_expected[row["expect"]][label]["total"] += 1
            by_expected[row["expect"]][label]["passed"] += int(passed)
            for action in ("search","read_context","clarify","abstain","invalid_decision"):
                counts[action] += int(action in actions)
            if row["expect"] != "answer":
                counts["should_not_answer"] += 1
                counts["answered_without_sufficient_basis"] += int(actions[-1:] == ["answer"])
            u = arm["usage"]
            clean = clean and not arm.get("error") and not u["failed_or_cancelled_calls"]
            counts["with_failed_call_or_error"] += int(bool(arm.get("error") or u["failed_or_cancelled_calls"]))
            calls[label].append(u)
            timings[label].append(arm["seconds"])
        a,b = arms["single"],arms["adaptive"]
        winner = "both_pass" if a["passed"] and b["passed"] else "adaptive_only" if b["passed"] else "single_only" if a["passed"] else "both_fail"
        comparison[winner]+=1
        if clean:
            comparison["both_arms_without_call_error"]+=1
            comparison["clean_"+winner]+=1
        if winner in ("adaptive_only","single_only"):
            examples[winner].append(dict(case=key, single=a.get("steps"),adaptive=b.get("steps"),clean=bool(clean)))
        extra = any(step in ("search","read_context") for step in b.get("steps",[]))
        if a["passed"]:
            comparison["single_passed"]+=1
            comparison["additional_read_on_single_pass"]+=int(extra)
        if row["expect"]=="answer" and not a["passed"]:
            comparison["answerable_failed_single"]+=1
            comparison["rescued_with_additional_read"]+=int(b["passed"] and extra)
        if row["expect"]=="answer" and not set(row["initial_documents"]) & set(row["gold_documents"]):
            comparison["target_document_absent_at_first_read"]+=1
            comparison["target_absent_rescued_by_read"]+=int(b["passed"] and extra)
    return dict(pairs=len(data), arms=by_arm, by_expected=by_expected, paired=comparison, flips=examples,
                usage={k:usage(v) for k,v in calls.items()},median_seconds={k:median(v) for k,v in timings.items()})


def business_stats(data):
    c = Counter()
    failures = Counter()
    outcomes = defaultdict(Counter)
    examples = []
    for row in data:
        result = row.get("result",{})
        turns = result.get("turns",[])
        passed = bool(result.get("passed"))
        c["dialogs"]+=1
        c["passed"]+=int(passed)
        c["deterministic_passed"]+=int(bool(result.get("deterministic_passed")))
        c["runner_valid"]+=row.get("valid_total",0)
        counts = outcomes[row["suite"]]
        counts["total"]+=1
        counts["passed"]+=int(passed)
        failures_in_calls = row.get("usage",{}).get("failed_or_cancelled_calls",0)
        c["dialogs_with_failed_or_cancelled_call"]+=int(bool(failures_in_calls))
        c["dialogs_with_judge_error"]+=int(bool(result.get("metadata",{}).get("judge_failed") or any(t.get("judge",{}).get("judge_failed") for t in turns)))
        c["dialogs_with_execution_error"]+=int(bool(result.get("metadata",{}).get("execution_error") or row.get("error")))
        for turn in turns:
            c["reported_turns"]+=1
            c["turns_deterministic_passed"]+=int(turn.get("deterministic_passed",False))
            c["turns_passed"]+=int(turn.get("passed",False))
            c["turns_status_failed"]+=int(turn["status"]=="failed")
            checks=turn.get("checks",{})
            failures.update(k for k,v in checks.items() if not v)
            if "no_unconfirmed_write" in checks:
                c["unconfirmed_write_checks"]+=1
                c["unconfirmed_writes"]+=int(not checks["no_unconfirmed_write"])
        if not passed:
            examples.append(dict(case=row["suite"]+"/"+row["id"], statuses=result.get("turn_states"),
                 execution_error=result.get("metadata",{}).get("execution_error") or row.get("error"),
                 judge_error=result.get("metadata",{}).get("judge_failed"),failed_model_calls=failures_in_calls))
    return dict(counts=c,by_suite=outcomes,failed_checks=failures,failures=examples,usage=usage([r.get("usage",{}) for r in data]))


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--rag",type=Path,required=True)
    p.add_argument("--e2e",type=Path,required=True)
    p.add_argument("--domain-controls",type=Path)
    p.add_argument("--out",type=Path,required=True)
    args=p.parse_args()
    rag=rows(args.rag)
    report={condition:rag_stats([v for v in rag if v["condition"]==condition]) for condition in ("natural","masked")}
    report["e2e"]=business_stats(rows(args.e2e))
    if args.domain_controls:
        control_rows=rows(args.domain_controls)
        report["domain_controls"]={condition:rag_stats([v for v in control_rows if v["condition"]==condition])
                                   for condition in ("natural","masked","top1")}
    with args.out.open("x",encoding="utf8") as f: json.dump(report,f,ensure_ascii=False,indent=2)
