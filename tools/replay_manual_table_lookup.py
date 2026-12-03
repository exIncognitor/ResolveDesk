"""Check exact cells and two source spans using frozen first hits from the DS13560 experiments."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from resolvedesk.retrieval import HybridKnowledge
from resolvedesk.store import Principal, Store
from resolvedesk.table_lookup import lookup_table_row
from tools.compare_public_manual import ROOT, digest, normalize, write_new


# Selectors are supplied by the evaluator. These cases measure the reader given
# a document and key, separately from ranking or a model's choice of arguments.
CASES = {
    "ts_cal2": ("TS_CAL2", "Temperature sensor", {"Memory address": "0x1FFF 75CA - 0x1FFF 75CB"}),
    "io_supply": ("V DDIO2", "General operating conditions", {"Min": "1.65", "Max": "3.6", "Unit": "V"}),
    "ahb_limit": ("f HCLK", "General operating conditions", {"Max": "64", "Unit": "MHz"}),
    "hsi16_30": ("f HSI16", "RC oscillator", {"Min": "15.88", "Max": "16.08", "Unit": "MHz"}),
    "iwdg_div16": ("/16", "Timer characteristics", {"Min timeout RL[11:0]= 0x000": "0.500",
                   "Max timeout RL[11:0]= 0xFFF": "2048", "Unit": "ms"}),
    "reset_pullup": ("R PU", "NRST input characteristics", {"Min": "25", "Typ": "40", "Max": "55", "Unit": "k Ω"}),
    "reset_filter": ("V F(NRST)", "NRST input characteristics", {"Max": "70", "Unit": "ns"}),
}


def lookup_cases(kb, reader, source, records):
    rows = []
    for case_id, (key, section, values) in CASES.items():
        hit = records[case_id]["hits"][0]
        with kb.store.db() as db:
            chunk = db.execute('SELECT id,content FROM chunks WHERE tenant=? AND document_id=? AND start=? AND "end"=?',
                               (reader.tenant, "DS13560", hit["start"], hit["end"])).fetchone()
        anchor = "C-" + chunk["id"]
        if (hit.get("id", anchor) != anchor or chunk["content"] != source[hit["start"]:hit["end"]]
                or hit.get("content_sha256", digest(chunk["content"].encode())) != digest(chunk["content"].encode())):
            raise ValueError("Unable to reproduce first retrieval hit")
        row, sources = lookup_table_row(kb, reader, anchor, key)
        first_status = row["status"]
        if first_status == "ambiguous_row":
            options = [o for o in row["options"] if section in o["section"]]
            if len(options) != 1:
                raise ValueError(f"{case_id}: expected a unique section choice")
            opt, = options
            row, sources = lookup_table_row(kb, reader, anchor, key, section=opt["section"], row_start=opt["row_start"])
        if row["status"] != "found" or section not in row["section"]:
            raise ValueError(f"{case_id}: row or section mismatch")
        lines = {}
        for kind, spans in row["evidence"].items():
            pieces = []
            for span in spans:
                part = sources[span["citation"]]
                excerpt = part["content"][span["start"]-part["start"]:span["end"]-part["start"]]
                if not excerpt or excerpt != source[span["start"]:span["end"]]:
                    raise ValueError("Invalid source span")
                pieces.append(excerpt)
            line = "".join(pieces)
            if line != source[spans[0]["start"]:spans[-1]["end"]]:
                raise ValueError("Noncontiguous source evidence")
            lines[kind] = [cell.strip() for cell in line.strip().strip("|").split("|")]
        actual = {c["column"]: c["value"] for c in row["cells"]}
        raw = dict(zip(lines["header"], lines["row"], strict=True))
        if lines["row"][0] != key or any(normalize(actual[k]) != normalize(v) or raw[k] != actual[k] for k,v in values.items()):
            raise ValueError(f"{case_id}: unexpected value or column")
        rows.append(dict(id=case_id, anchor=anchor, first_status=first_status, section=row["section"],
                         verified_cells=values, evidence=row["evidence"]))
    return rows


def replay():
    suite = json.loads((ROOT/"evaluation/public_manual_ds13560.json").read_bytes())
    parent, holdout = [json.loads((ROOT/"reports"/name).read_bytes()) for name in
                       ("public-ds13560-parent.json", "ds13560-table-passages-holdout.json")]
    raw = httpx.get(suite["source"], timeout=30).raise_for_status().content
    if not digest(raw) == suite["sha256"] == parent["manual_sha256"] == holdout["source_sha256"]:
        raise ValueError("Input document changed")
    source = raw.decode()
    records = {r["id"]: r for r in parent["local"]["rows"] + holdout["original"]["rows"]}
    with TemporaryDirectory(prefix="resolvedesk-table-reader-") as scratch:
        store = Store(Path(scratch)/"benchmark.sqlite3")
        try:
            kb = HybridKnowledge(store)
            staff = Principal("benchmark", "reviewer", "support")
            entry = kb.add(staff, suite["document"], suite["title"], source, metadata={
                "material_type": "technical_reference", "applicability": suite["applicability"],
                "source_urls": [suite["publisher_url"]], "domains": ["device_service"],
                "source_checked_on": "2026-11-27", "effective_from": 1, "expires_at": 4102444700})
            kb.publication_action(staff, suite["document"], "publish", entry["version"], 1, "Isolated table reader replay")
            rows = lookup_cases(kb, Principal("benchmark", "reader", "employee"), source, records)
        finally:
            store.close()
    return dict(manual_sha256=digest(raw), chunks=entry["chunks"], cases=len(rows), rows=rows,
                method="Frozen first-hit replay with supplied row keys and section hints, three published comparison questions and four additional table questions. SQL publication, reader and span verification run anew. No ranking, model argument selection or peer reader score.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists():
        raise FileExistsError("Choose a new output path")
    write_new(args.out, replay())
