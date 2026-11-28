"""Fetch the two frozen public IT fixtures into the local evaluation cache only."""
import gzip
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "data/public-eval"
ASK_REV = "4d0a9169ef0bfa4c93ff1aa9f25bc426a7fa559e"
ASK_CACHE = CACHE / "askubuntu-4d0a9169"
ASK_FILES = {
    "test.txt": "5d659c24836bd8ad0a486d353386f1ca3780191e2df6abd58accbfcbb726c4ad",
    "text_tokenized.txt.gz": "f4af6d14f91727d822cfd0ef847591fa8be72efb2c467e6ff1e828e93fa11920",
}
MANIFEST = ROOT / "evaluation/public_it_manuals_v1.json"


def source_bytes(path, url, expected, git_blob=False):
    if path.is_file():
        data = path.read_bytes()
    else:
        with requests.Session() as session:
            session.mount("https://", HTTPAdapter(max_retries=Retry(total=3, backoff_factor=0.5,
                          status_forcelist=(429, 502, 503, 504))))
            result = session.get(url, timeout=(10, 80))
            result.raise_for_status()
            data = result.content
    if git_blob:
        digest = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
    else:
        digest = hashlib.sha256(data).hexdigest()
    if digest != expected:
        raise ValueError(f"Unexpected source bytes: {path}")
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as out:
            out.write(data)
    return data


def manuals():
    cfg = json.loads(MANIFEST.read_bytes())
    cache = CACHE / ("k8s-" + cfg["revision"][:8])

    def load(item):
        path, sha = item
        url = f"https://raw.githubusercontent.com/kubernetes/website/{cfg['revision']}/{cfg['prefix']}{path}"
        return path, source_bytes(cache / path, url, sha, git_blob=True).decode("utf-8-sig")

    with ThreadPoolExecutor(max_workers=6) as pool:
        return dict(pool.map(load, sorted(cfg["documents"].items())))


def askubuntu():
    for name, digest in ASK_FILES.items():
        source_bytes(ASK_CACHE / name,
                     f"https://raw.githubusercontent.com/taolei87/askubuntu/{ASK_REV}/{name}", digest)
    cases = []
    candidates = set()
    for line in (ASK_CACHE / "test.txt").read_text(encoding="utf8").splitlines():
        query, positives, pool, _ = line.split("\t")
        pool = pool.split()
        relevant = set(positives.split())
        assert relevant <= set(pool) and query not in pool and len(set(pool)) == len(pool)
        cases.append((query, relevant, pool))
        candidates.update(pool)
    wanted = candidates | {q for q, _, _ in cases}
    with gzip.open(ASK_CACHE / "text_tokenized.txt.gz", "rt", encoding="utf8") as data:
        titles = {}
        for line in data:
            key, title, *_ = line.rstrip("\n").split("\t")
            if key in wanted:
                titles[key] = title
    assert titles.keys() == wanted
    return cases, candidates, titles
