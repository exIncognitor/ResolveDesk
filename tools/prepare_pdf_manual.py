"""Prepare a reviewer-selected, text-layer PDF for the existing JSON knowledge upload.

Optional workstation dependency: python -m pip install pypdf==7.0.0
Usage: python -m tools.prepare_pdf_manual manual.pdf review.json --document-id manual-id
"""
import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
import unicodedata


LIMIT = 10 * 1024 * 1024
MAX_PAGES = 500


def key(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def literal_line(line):
    if re.match(r"^\s*(?:#{1,6}\s|~~~|```)", line):
        return re.sub(r"^(\s*)", r"\1\\", line, count=1)
    return line


NUMBERED = re.compile(r"^\d+(?:\.\d+)*\.?\s+\S")
CAPTION = re.compile(r"^(?:table|figure)\s+\d+\b")


def verifiable(labels, numbered, counts):
    return all(counts[name] == 1 for name in numbered) and all(
        CAPTION.match(name) for name in labels - numbered)


@dataclass
class Manual:
    sha256: str
    pages: list[str]
    bookmarks: dict[int, set[str]]

    def markdown(self, bookmarks=True):
        return self.page_layout(bookmarks)[0]

    def page_layout(self, bookmarks=True):
        """Render searchable pages and map verifiable chapters into that exact text."""
        blocks, ranges = [], []
        offset = 0
        start = None

        def close():
            nonlocal start
            if start is not None:
                ranges.append({"start": start, "end": offset})
                start = None

        def append(line):
            nonlocal offset
            blocks.append(line)
            offset += len(line) + 1

        for page, body in enumerate(self.pages, 1):
            lines = body.splitlines()
            counts = Counter(map(key, lines))
            labels = self.bookmarks.get(page, set()) if bookmarks else set()
            numbered = {label for label in labels if NUMBERED.match(label)}
            if not body.strip() or not verifiable(labels, numbered, counts):
                close()
                numbered = set()
            if not body.strip():
                continue
            if lines and key(lines[0]) in numbered:
                close()
            append(f"# PDF p. {page}")
            for line in lines:
                label = key(line)
                if label in numbered:
                    close()
                    start = offset
                if label in labels and counts[label] == 1:
                    append("## " + line.strip())
                else:
                    append(literal_line(line))
        close()
        return "\n".join(blocks) + "\n", ranges

    def numbered_chapters(self):
        """Keep physical pages inside numbered sections. Unplaced boundaries reset the chapter."""
        blocks = []
        in_chapter = False
        for page, body in enumerate(self.pages, 1):
            labels = self.bookmarks.get(page, set())
            lines = body.splitlines()
            counts = Counter(map(key, lines))
            titles = {name for name in labels if NUMBERED.match(name)}
            # A missing heading's position within the page is unknown. Keep
            # the page available without silently attaching it to a neighbor.
            if not verifiable(labels, titles, counts):
                in_chapter = False
                titles = set()
            if not body.strip():
                if in_chapter:
                    # A scan-only page interrupts the sequence of verifiable text.
                    blocks.append(f"# PDF p. {page}")
                in_chapter = False
                continue
            page_marker = f"PDF p. {page}"
            needs_page_marker = True
            for line in lines:
                if key(line) in titles:
                    blocks.append("# " + line.strip())
                    blocks.append("## " + page_marker)
                    in_chapter = True
                    needs_page_marker = False
                else:
                    if needs_page_marker:
                        blocks.append(("## " if in_chapter else "# ") + page_marker)
                        needs_page_marker = False
                    blocks.append(literal_line(line))
        return "\n".join(blocks) + "\n"


def read_manual(path):
    from pypdf import PdfReader

    with path.open("rb") as stream:
        raw = stream.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError("PDF exceeds 10 MiB")
    reader = PdfReader(BytesIO(raw))
    if reader.is_encrypted:
        raise ValueError("Select an unencrypted PDF")
    if not 1 <= len(reader.pages) <= MAX_PAGES:
        raise ValueError(f"Expected 1-{MAX_PAGES} physical pages")
    pages = []
    total = 0
    for page in reader.pages:
        body = (page.extract_text() or "").replace("\x00", "")
        total += len(body.encode())
        if total > LIMIT:
            raise ValueError("Extracted text exceeds 10 MiB")
        pages.append(body)
    if not any(text.strip() for text in pages):
        raise ValueError("No text layer found; OCR is required")
    bookmarks = defaultdict(set)
    todo = list(reader.outline)
    while todo:
        dest = todo.pop()
        if isinstance(dest, list):
            todo.extend(dest)
            continue
        page = reader.get_destination_page_number(dest)
        label = key(dest.title or "")
        if page is not None and 0 <= page < len(pages) and label:
            bookmarks[page + 1].add(label)
    return Manual(sha256(raw).hexdigest(), pages, bookmarks)


def prepare_upload(manual, document_id, title, bookmarks, *, numbered_chapters=False):
    if not document_id.strip() or len(document_id) > 100 or not title.strip() or len(title) > 200:
        raise ValueError("Expected a document ID of 1-100 characters and a title of 1-200")
    content, ranges = (manual.numbered_chapters(), []) if numbered_chapters else manual.page_layout(bookmarks)
    doc = {"document_id": document_id, "title": title, "content": content}
    if ranges:
        doc["chapter_ranges"] = ranges
    payload = json.dumps([doc], ensure_ascii=False, indent=2).encode()
    if len(payload) > LIMIT:
        raise ValueError("Prepared JSON exceeds the upload limit")
    return payload


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--document-id", required=True)
    parser.add_argument("--title")
    layout = parser.add_mutually_exclusive_group()
    layout.add_argument("--page-only", action="store_true", help="Do not mark PDF bookmark headings")
    layout.add_argument("--numbered-chapters", action="store_true",
                        help="Keep pages inside verifiable numbered bookmark sections for cross-page reading")
    args = parser.parse_args()
    if args.output.suffix.lower() != ".json":
        parser.error("Choose a new .json output file")
    manual = read_manual(args.pdf)
    payload = prepare_upload(manual, args.document_id, args.title or args.pdf.stem, not args.page_only,
                             numbered_chapters=args.numbered_chapters)
    with args.output.open("xb") as output:
        output.write(payload)
    print(json.dumps({"source_sha256": manual.sha256, "pages": len(manual.pages),
                      "pages_without_text": [i for i, t in enumerate(manual.pages, 1) if not t.strip()],
                      "upload_bytes": len(payload)}))


if __name__ == "__main__":
    main()
