"""Check complete keyed rows against frozen DS13560 hits in both source representations."""
import argparse
import json
from pathlib import Path

import httpx

from tools.compare_public_manual import PUBLIC, ROOT, digest, normalize, write_new


# Fields identify a particular row in the source. Values and headers for all
# columns are extracted from that row, not copied from a search response.
TARGETS = {"ts_cal2": ("3.14.1 Temperature sensor", "TS_CAL2", "130 °C"),
           "io_supply": ("5.3.1 General operating conditions", "V DDIO2", "External supply voltage for selected I/Os"),
           "ahb_limit": ("5.3.1 General operating conditions", "f HCLK", "Internal AHB clock frequency")}


def cells(line):
    return [value.strip() for value in line.strip().strip("|").split("|")]


def source_row(source, section, key, qualifier):
    rows = []
    previous, headers = [], []
    current = ""
    for line in source.splitlines():
        if line.startswith("## "):
            current = line[3:].strip()
        if current != section:
            continue
        if not line.strip().startswith("|"):
            previous, headers = [], []
            continue
        values = cells(line)
        if all(value.strip(":").strip("-") == "" and "-" in value for value in values):
            headers = previous
        elif len(headers) == len(values) and values[0] == key and qualifier in line:
            rows.append((headers, values))
        previous = values
    if not rows or any(row != rows[0] for row in rows):
        raise ValueError(f"Absent or ambiguous reference row for {key}")
    return rows[0]


def contains_row(text, headers, values):
    normalized = [normalize(value) for value in values]
    if any([normalize(value) for value in cells(line)] == normalized
           for line in text.splitlines() if line.strip().startswith("|")):
        return True
    # A public API hit can serialize a table as sentences. Require a complete
    # sequence for one row key, including units and the Min/Max associations.
    fields = [f"{values[0]}, {header} = {value}" for header, value in zip(headers[1:], values[1:], strict=True)]
    return normalize(". ".join(fields)) in normalize(text)


def audit():
    suite_path = ROOT / "evaluation/public_manual_ds13560.json"
    peer_path = ROOT / "reports/public-ds13560-peer.json"
    local_path = ROOT / "reports/public-ds13560-parent.json"
    suite, peer, local = [json.loads(p.read_bytes()) for p in (suite_path, peer_path, local_path)]
    if local["capture_sha256"] != digest(peer_path.read_bytes()) or peer["suite_sha256"] != digest(suite_path.read_bytes()):
        raise ValueError("Frozen inputs do not match")
    rows = []
    with httpx.Client(timeout=30) as http:
        raw = http.get(suite["source"]).raise_for_status().content
        if digest(raw) != suite["sha256"]:
            raise ValueError("Source manual changed")
        source = raw.decode()
        for case, recorded, native in zip(suite["cases"], peer["rows"], local["local"]["rows"], strict=True):
            if case["id"] not in TARGETS:
                continue
            headers, values = source_row(source, *TARGETS[case["id"]])
            request = {"query": case["query"], "top_k": 5, "detail": "full",
                       "scope": {"docs": [suite["document"]], "targets": [], "doc_types": []}}
            current = http.post(PUBLIC + "/api/v2/search", json=request).raise_for_status().json()
            if current.get("degraded") or current["generation"] != peer["generation"]:
                raise ValueError("Peer service changed")
            hits = [h["chunk"]["text"] for h in current["hits"]]
            spans = [source[h["start"]:h["end"]] for h in native["hits"]]
            row = {"id": case["id"], "row_key": values[0], "columns": headers}
            for label, texts, saved in (("peer", hits, recorded), ("local", spans, native)):
                if saved["id"] != case["id"] or [digest(t.encode()) for t in texts] != [h["content_sha256"] for h in saved["hits"]]:
                    raise ValueError("Scored text or rank order changed")
                row[label+"_complete_row_rank"] = next((i for i, t in enumerate(texts, 1)
                                                        if contains_row(t, headers, values)), None)
            # Negative control with genuine numbers and headers but another row's identity.
            wrong = ". ".join(f"Other row, {h} = {v}" for h, v in zip(headers[1:], values[1:], strict=True))
            if contains_row(wrong, headers, values):
                raise AssertionError("Unrelated row accepted")
            rows.append(row)
    return {"method": "Post-hoc complete-row audit. Same 3 table questions and same candidate bytes as the primary ranking. Full row identity and all column values must match the authoritative table. Separate from primary metrics.",
            "source_sha256": digest(raw), "local_report_sha256": digest(local_path.read_bytes()),
            "peer_capture_sha256": digest(peer_path.read_bytes()), "rows": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists():
        raise FileExistsError("Choose a new output path")
    write_new(args.out, audit())
