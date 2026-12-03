"""Freeze SQLite result-code entries and independently linked Stack Overflow questions.

Queries contain the question title and, in the second arm, only SQLITE_ symbols
actually visible in the question body. Answer hyperlinks supply section labels.
"""
import argparse
from datetime import datetime, timezone
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
import re
import time
from urllib.parse import urlsplit

import httpx

from tools.compare_public_manual import digest, write_new


SOURCE = "https://www.sqlite.org/rescode.html"
API = "https://api.stackexchange.com/2.3/"
ENTRY = re.compile(r"""<a name="([a-z0-9_]+)"></a>\s*<h3>\((\d+)\) (SQLITE_[A-Z0-9_]+)</h3>""")
SYMBOL = re.compile(r"(?<![A-Za-z0-9_])SQLITE_[A-Z0-9_]+(?![A-Za-z0-9_])")


class Body(HTMLParser):
    def __init__(self, markup):
        super().__init__()
        self.parts = []
        self.links = []
        self.feed(markup)
        self.close()

    def handle_data(self, data):
        self.parts.append(data)

    def handle_starttag(self, tag, attrs):
        if tag == "a" and dict(attrs).get("href"):
            self.links.append(urlsplit(dict(attrs)["href"]))
        if tag in {"p", "li", "br", "pre"}:
            self.parts.append("\n")

    def text(self):
        return " ".join("".join(self.parts).split())


def entries(html):
    # Match the documented numbered entries, excluding the alphabetical TOC.
    html = html.split('<p align="center"><small><i>This page was last updated')[0]
    headings = list(ENTRY.finditer(html))
    records = {}
    for i, heading in enumerate(headings):
        anchor, number, title = heading.groups()
        assert title == "SQLITE_" + anchor.upper() and anchor not in records
        end = headings[i + 1].start() if i + 1 < len(headings) else len(html)
        records[anchor] = {"number": int(number), "title": title, "body": Body(html[heading.end():end]).text()}
    assert len(records) >= 100 and all(r["body"] for r in records.values())
    return records


def pages(http, route, **params):
    out = []
    for page in range(1, 11):
        result = http.get(API + route, params={"site":"stackoverflow", "pagesize":100, "page":page, **params})
        data = result.raise_for_status().json()
        out.extend(data["items"])
        if "backoff" in data:
            time.sleep(data["backoff"])
        if not data["has_more"]:
            return out
    raise ValueError("Search exceeded the fixed ten-page collection limit")


def get_posts(http, route, ids):
    unique = sorted(set(ids))
    out = []
    for n in range(0, len(unique), 100):
        path = route + "/" + ";".join(map(str, unique[n:n + 100]))
        out.extend(pages(http, path, filter="withbody"))
    return out


def capture():
    with httpx.Client(timeout=25, follow_redirects=True) as http:
        raw = http.get(SOURCE).raise_for_status().content
        catalog = entries(raw.decode("utf8"))
        matches = pages(http, "search/excerpts", url="*sqlite.org/rescode.html*", sort="votes", order="desc")
        answers = get_posts(http, "answers", [p["answer_id"] for p in matches
                                              if p["item_type"] == "answer" and p.get("is_accepted")])
        questions = {q["question_id"]: q for q in get_posts(http, "questions", [a["question_id"] for a in answers])}
    cases = []
    for a in sorted(answers, key=lambda x: x["question_id"]):
        q = questions.get(a["question_id"])
        if not q or q.get("accepted_answer_id") != a["answer_id"]:
            continue
        anchors = sorted({u.fragment for u in Body(a["body"]).links
                          if u.hostname in {"sqlite.org", "www.sqlite.org"} and u.path == "/rescode.html"
                          and u.fragment in catalog})
        if not anchors:
            continue
        cases.append({"id": str(q["question_id"]), "query": unescape(q["title"]),
                      "user_symbols": sorted(set(SYMBOL.findall(Body(q["body"]).text()))),
                      "targets": [catalog[k]["title"] for k in anchors],
                      "question_url": q["link"], "answer_url": "https://stackoverflow.com/a/" + str(a["answer_id"]),
                      "question_author": q["owner"]["display_name"], "author_url": q["owner"].get("link"),
                      "question_license": q["content_license"]})
    assert cases and len({c["id"] for c in cases}) == len(cases)
    return {"captured_utc": datetime.now(timezone.utc).isoformat(), "source": SOURCE,
            "sqlite_source_sha256": digest(raw), "catalog": catalog, "cases": cases,
            "search_results": len(matches), "accepted_answers": len(answers),
            "selection": "All returned accepted answers whose link fragment names a numbered result-code entry. "
                         "Question titles attributed to their linked authors under the indicated Stack Overflow licenses. "
                         "No question or answer bodies reproduced. SQLite reference text is public domain."}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    if args.out.exists():
        parser.error("Choose a new output path")
    result = capture()
    write_new(args.out, result)
    print(len(result["catalog"]), "entries;", len(result["cases"]), "linked questions")
