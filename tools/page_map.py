#!/usr/bin/env python3
"""
page_map.py — map lines of the SRD 5.2 markdown to pages of the official PDF.

The markdown conversion dropped the PDF's page breaks, so page provenance is
recovered here, deterministically, from the official file (SRD_CC_v5.2.pdf,
https://www.dndbeyond.com/srd). The PDF is not stored in this repository; its
sha256 is recorded in the output and in content/sources.json.

Method. `pdftotext` gives the text of each page. Every page and every markdown line
is reduced to lower-case letters and digits only, which also undoes the PDF's
end-of-line hyphenation ("en-/counter" -> "encounter"). Walking the markdown in
order, with a cursor on the current page:

  * a monster (Monsters A–Z, Animals) on the page of its chapter that has a line
    equal to its name and, if one does, also its type line — the PDF does not print
    stat blocks in alphabetical order;
  * any other heading is located on the first page, from the cursor to cursor+3, that has a
    line equal to the heading (cursor+12 for H1/H2 headings, after full-page art);
  * a table row on the first page from the cursor to cursor+2 that has a line
    starting with its first cell;
  * a prose line on the first page from the cursor to cursor+2 whose text contains
    the line's first 40 characters (only lines with at least 24);

and the cursor moves to that page. Table-of-contents pages are skipped. Lines that
are not located inherit the page of the nearest located line above them. In this PDF
the printed page number equals the physical page index (page 1 is "Legal
Information", printed 1), so one number serves as both.

    python3 tools/page_map.py --pdf /path/to/SRD_CC_v5.2.pdf --corpus ../dndsrd5.2_markdown

Writes ontology/_extract/pages.json.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import srdmd  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GENERIC = {"traits", "actions", "bonusactions", "reactions", "legendaryactions"}


def alnum(s):
    s = s.lower().replace("’", "'")
    return re.sub(r"[^a-z0-9]", "", s)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pdf", required=True)
    ap.add_argument("--corpus", default=os.path.join(ROOT, "..", "dndsrd5.2_markdown"))
    ap.add_argument("--out", default=os.path.join(ROOT, "ontology", "_extract", "pages.json"))
    args = ap.parse_args()

    sha = hashlib.sha256(open(args.pdf, "rb").read()).hexdigest()
    txt = subprocess.run(["pdftotext", args.pdf, "-"], check=True,
                         stdout=subprocess.PIPE).stdout.decode("utf-8")
    pages = txt.split("\f")
    if pages and not pages[-1].strip():
        pages = pages[:-1]
    toc = {i for i, p in enumerate(pages)
           if sum(1 for l in p.splitlines() if re.search(r"\.{5,}\s*\d+\s*$", l)) >= 15}
    page_lines = [set(alnum(l) for l in p.splitlines() if l.strip()) for p in pages]
    page_lines_list = [[alnum(l) for l in p.splitlines() if l.strip()] for p in pages]
    page_flat = [alnum(p) for p in pages]

    doc = srdmd.load(os.path.join(os.path.abspath(args.corpus), "DND-SRD-5.2-CC.md"))
    heading_at = {n.line: n for n in doc.root.walk() if n.level > 0}

    cur = 0
    located = {}
    headings = {}
    stats = {"headings": 0, "headings_located": 0, "rows": 0, "rows_located": 0,
             "prose": 0, "prose_located": 0}

    def search(start, width, pred):
        for i in range(start, min(len(pages), start + width + 1)):
            if i in toc:
                continue
            if pred(i):
                return i
        return None

    # stat blocks are not in alphabetical order in the PDF (dragons, for one, are
    # grouped by colour), so a monster is found by its name line anywhere in its
    # chapter, preferring the page that also carries its type line
    chapter_floor = {}
    for ln, raw in enumerate(doc.lines, start=1):
        s = raw.strip()
        if not s:
            continue
        node = heading_at.get(ln)
        if node is not None and node.level == 2 and node.chapter in ("Monsters A–Z", "Animals"):
            key = alnum(node.title)
            floor = chapter_floor.setdefault(node.chapter, cur)
            body = [l for l in doc.lines[node.line:node.end] if l.strip()]
            tkey = alnum(srdmd.clean_inline(body[0])) if body else ""
            cands = [i for i in range(floor, len(pages)) if i not in toc and key in page_lines[i]]
            both = [i for i in cands if tkey and tkey in page_flat[i]]
            stats["headings"] += 1
            hit = (both or cands or [None])[0]
            if hit is not None:
                stats["headings_located"] += 1
                located[ln] = hit + 1
                headings[ln] = hit + 1
                cur = hit
            continue
        if ln in heading_at:
            key = alnum(heading_at[ln].title)
            if not key:
                continue
            stats["headings"] += 1
            hit = search(cur, 3, lambda i: key in page_lines[i])
            if hit is None and len(key) >= 12:      # heading split over two PDF lines
                hit = search(cur, 3, lambda i: key in page_flat[i])
            if hit is None and heading_at[ln].level <= 2 and key not in GENERIC:
                hit = search(cur, 12, lambda i: key in page_lines[i])   # a chapter after full-page art
            if hit is not None:
                stats["headings_located"] += 1
                located[ln] = hit + 1
                headings[ln] = hit + 1
                if key not in GENERIC:
                    cur = hit
            continue
        if s.startswith("|"):
            cells = [c.strip() for c in s.strip("|").split("|")]
            if not cells or re.match(r"^:?-+:?$", cells[0]):
                continue
            key = alnum(srdmd.clean_inline(cells[0]))
            if len(key) < 4:
                continue
            stats["rows"] += 1
            hit = search(cur, 2, lambda i: any(l.startswith(key) for l in page_lines_list[i]))
            if hit is not None:
                stats["rows_located"] += 1
                located[ln] = hit + 1
                cur = hit
            continue
        if s.startswith("Table:"):
            continue
        key = alnum(srdmd.clean_inline(re.sub(r"^[-*•>\s]+", "", s)))[:40]
        if len(key) < 24:
            continue
        stats["prose"] += 1
        hit = search(cur, 2, lambda i: key in page_flat[i])
        if hit is not None:
            stats["prose_located"] += 1
            located[ln] = hit + 1
            cur = hit

    # check against the PDF's own table of contents: every title that occurs once in
    # the contents and once among the markdown headings must land on the listed page
    toc_pages = {}
    for i in sorted(toc):
        for l in pages[i].splitlines():
            m = re.match(r"^(.+?)\.{3,}\s*(\d+)\s*$", l.strip())
            if m:
                toc_pages.setdefault(alnum(m.group(1)), []).append(int(m.group(2)))
    md_count = {}
    for n in heading_at.values():
        md_count[alnum(n.title)] = md_count.get(alnum(n.title), 0) + 1
    check = {"compared": 0, "agree": 0, "disagree": []}
    for ln, n in sorted(heading_at.items()):
        k = alnum(n.title)
        if len(toc_pages.get(k, [])) == 1 and md_count.get(k) == 1:
            check["compared"] += 1
            want, got = toc_pages[k][0], headings.get(ln)
            if got == want:
                check["agree"] += 1
            else:
                check["disagree"].append({"line": ln, "heading": n.title, "toc": want, "mapped": got})
    stats["toc_check"] = {"compared": check["compared"], "agree": check["agree"],
                          "disagree": len(check["disagree"])}

    out = {
        "pdf": {"file": os.path.basename(args.pdf), "sha256": sha, "pages": len(pages),
                "toc_pages_skipped": sorted(i + 1 for i in toc),
                "page_label_equals_index": True},
        "method": "tools/page_map.py (pdftotext + monotone alphanumeric matching)",
        "stats": stats,
        "toc_disagreements": check["disagree"],
        "headings": {str(k): v for k, v in sorted(headings.items())},
        "lines": {str(k): v for k, v in sorted(located.items())},
    }
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=0, sort_keys=False)
    print("pdf sha256 %s, %d pages (toc skipped: %s)" % (sha, len(pages), out["pdf"]["toc_pages_skipped"]))
    print(json.dumps(stats))


if __name__ == "__main__":
    main()
