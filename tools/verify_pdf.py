#!/usr/bin/env python3
"""
verify_pdf.py — check extracted entries against the official SRD 5.2 PDF.

For every spell, monster, magic item and feat, the type line taken from the
markdown (e.g. "Small Fey (Goblinoid), Chaotic Neutral") must occur, reduced to
letters and digits, on the PDF page the entry was mapped to or the next one. Entries
where it does not are conversion differences between the markdown and the PDF; they
are listed in ontology/_extract/pdf_check.json, together with the PDF's wording when
a line on that page has the same ending (the alignment, the rarity, …).

    python3 tools/verify_pdf.py --pdf /path/to/SRD_CC_v5.2.pdf
"""
import argparse
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from page_map import alnum  # noqa: E402
from extract_srd import strip_md  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pdf", required=True)
    ap.add_argument("--corpus", default=os.path.join(ROOT, "..", "dndsrd5.2_markdown"))
    args = ap.parse_args()
    pages = subprocess.run(["pdftotext", args.pdf, "-"], check=True, stdout=subprocess.PIPE).stdout.decode().split("\f")
    flat = [alnum(p) for p in pages]
    lines = open(os.path.join(args.corpus, "DND-SRD-5.2-CC.md"), encoding="utf-8").read().split("\n")
    ents = json.load(open(os.path.join(ROOT, "ontology", "_extract", "entities.json"), encoding="utf-8"))["entities"]
    checked, diffs = 0, []
    for e in ents:
        if e["class"] not in ("Spell", "Monster", "MagicItem", "Feat") or not e.get("page"):
            continue
        body = [l for l in lines[e["lines"][0]:e["lines"][1]] if l.strip()]
        if not body:
            continue
        tl = strip_md(body[0])
        key = alnum(tl)
        p = e["page"] - 1
        checked += 1
        if any(key in flat[i] for i in range(p, min(len(pages), p + 2))):
            continue
        tail = alnum(tl.split(",")[-1])
        pdf_lines = [l.strip() for i in range(p, min(len(pages), p + 2)) for l in pages[i].splitlines()
                     if tail and alnum(l).endswith(tail) and len(l.strip()) < 120]
        diffs.append({"id": e["id"], "label": e["label"], "page": e["page"], "markdown": tl,
                      "pdf_candidates": pdf_lines[:3]})
    out = {"pdf": os.path.basename(args.pdf), "checked": checked, "differences": diffs}
    with open(os.path.join(ROOT, "ontology", "_extract", "pdf_check.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print("checked %d type lines against the PDF: %d differ" % (checked, len(diffs)))
    for d in diffs[:60]:
        print("  %s (p.%d): md %r | pdf %s" % (d["label"], d["page"], d["markdown"], d["pdf_candidates"][:1]))


if __name__ == "__main__":
    main()
