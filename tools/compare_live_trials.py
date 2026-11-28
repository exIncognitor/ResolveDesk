"""Compare repeated, independent service replays of the same frozen evaluation."""
import argparse
import json
from pathlib import Path


def compare(reports):
    if len(reports) < 2:
        raise ValueError("At least two independent runs are required")
    measurements = []
    identities = set()
    contract = case_ids = None
    for report in reports:
        result = report["result"]
        current = (report["dataset_sha256"], result["suite_id"], result["engine_identity"],
                   result["model_configuration"], report["fixture_sha256"])
        if contract is not None and current != contract:
            raise ValueError("Dataset, engine, scoring contract, model or knowledge changed")
        contract = current
        sandbox = result["sandbox"]["identity"]
        if sandbox in identities:
            raise ValueError("Duplicate run identity")
        identities.add(sandbox)
        rows = {row["test_id"]: row for row in result["results"]}
        if (not rows or len(rows) != result["total"] or len(rows) != len(result["results"])
                or result["requested_total"] != len(rows) or not result["judge_enabled"]):
            raise ValueError("Expected a full dialogue-only Judge replay")
        if case_ids is not None and rows.keys() != case_ids:
            raise ValueError("Case IDs changed")
        case_ids = rows.keys()
        measurements.append(rows)

    cases = []
    for case_id in case_ids:
        rows = [trial[case_id] for trial in measurements]
        errors = [bool(r["metadata"].get("judge_failed") or r["metadata"].get("execution_error")) for r in rows]
        passed = [r["passed"] and not err for r, err in zip(rows, errors)]
        cases.append({"case": case_id, "passed": passed, "errors": errors,
                      "execution": [r.get("deterministic_passed", False) for r in rows]})
    return {"trials": len(reports), "cases": cases, "suite_id": contract[1], "engine_identity":contract[2],
            "all_passed":sum(all(c["passed"]) for c in cases), "any_passed":sum(any(c["passed"]) for c in cases),
            "passed_trials":sum(sum(c["passed"]) for c in cases), "errors":sum(sum(c["errors"]) for c in cases)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", nargs="+", type=Path)
    args = parser.parse_args()
    print(json.dumps(compare([json.loads(path.read_bytes()) for path in args.reports]), indent=2, ensure_ascii=False))
