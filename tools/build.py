#!/usr/bin/env python3
"""
build.py — turn the SRD 5.2 markdown into an OntoRAG GitHub-as-storage dataset:
entity index + content chunks + embeddings + manifest. Adapted from
openfantasymap/amol-ontorag's tools/build.py; no language model is used anywhere.

Pipeline (tools/build_all.sh runs it end to end):
    extract_srd.py   corpus .md ─────────> ontology/_extract/entities.json (+ report)
    ttl_from_srd.py  extraction ─────────> ontology/world.ttl (entities block)
    build.py         world.ttl ──(rdflib)> ontology/entities.jsonl, properties.jsonl
                     corpus .md ─────────> content/chunks/srd-5.2.jsonl (entry-aware
                                            chunking, entity-linked, paged)
                     chunks ──(provider)─> embeddings/vectors/srd-5.2.jsonl
                     entities ─(provider)> embeddings/entities/*.jsonl
                     everything ─────────> content/sources.json, content/books.json,
                                            embeddings/config.json, manifest.json
    provenance.py    ────────────────────> orp: block of world.ttl

Embedding providers: ollama (a local server, real semantic vectors) or hashed (pure
stdlib, deterministic, lexical). The query side must use the same provider.
"""
import argparse
import bisect
import datetime as _dt
import glob
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import urllib.request
from collections import Counter, OrderedDict, defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import srdmd  # noqa: E402
import vocab  # noqa: E402
from extract_srd import strip_md, CLASS_LABEL  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = "https://www.fantasymaps.org/srd52-ontorag/id/"
PACK = "srd-5.2"
MD_NAME = "DND-SRD-5.2-CC.md"
CORPUS_REPO = "https://github.com/openfantasymap/dndsrd5.2_markdown"
PDF_URL = "https://media.dndbeyond.com/compendium-images/srd/5.2/SRD_CC_v5.2.pdf"
LICENSE = "CC-BY-4.0"
SPEC = "https://ontorag.org/vocab/dataset/0.1/"
ATTRIBUTION = ("This work includes material from the System Reference Document 5.2 (“SRD 5.2”) "
               "by Wizards of the Coast LLC, available at https://www.dndbeyond.com/srd. The SRD 5.2 "
               "is licensed under the Creative Commons Attribution 4.0 International License, "
               "available at https://creativecommons.org/licenses/by/4.0/legalcode.")

# Entries whose whole section (subsections included) is one retrieval unit.
ATOMIC = {"Spell", "Monster", "MagicItem", "Feat", "Background", "Species", "Condition",
          "RuleTerm", "Tool", "Gear", "Poison", "Trap", "Contagion", "ClassFeature"}
# Classes whose single-word names are linked only where the SRD marks them up
# (italic spell and magic-item names, bold creature names); multi-word names are
# linked wherever they occur.
MARKED = {"Spell", "MagicItem", "Monster"}
# Chunk file order, after the definition-first rule in main(): chapters whose
# entities are referenced most come first, so a consumer that lists an entity's
# chunks in file order (ontorag-mcp entity_chunks) shows its defining passage first.
CHAPTER_ORDER = ["Rules Glossary", "Equipment", "Classes", "Character Origins", "Feats",
                 "Spells", "Magic Items", "Monsters A–Z", "Animals", "Gameplay Toolbox",
                 "Playing the Game", "Character Creation", "Monsters"]
EXCLUDED_CHAPTERS = {"Legal Information"}     # carried verbatim in LICENSE.md instead

# --------------------------------------------------------------------------- #
#  ontology -> entity index
# --------------------------------------------------------------------------- #

def load_entities(ttl_path, ext_entities, reuse):
    """Project world.ttl onto the flat entity index: one record per extracted entity
    (plus the rule set). Types come from the graph, ordered primary-first."""
    from rdflib import Graph, RDF, RDFS, Namespace, URIRef
    from rdflib.namespace import SKOS
    g = Graph()
    g.parse(ttl_path, format="turtle")
    RPG = Namespace(vocab.RPG)

    def lits(s, p):
        return [str(o) for o in g.objects(s, p)]

    wanted = [(vocab.entity_iri(e, reuse), vocab.ordered_types(e, reuse)[0], e) for e in ext_entities]
    wanted.append((vocab.RULESET, ["rpg:RuleSet"], None))
    ents = []
    for iri, curies, x in wanted:
        s = URIRef(iri)
        gtypes = {str(t) for t in g.objects(s, RDF.type)}
        order = [vocab.curie_to_iri(c) for c in curies]
        missing = [t for t in order if t not in gtypes]
        if missing:
            raise SystemExit("%s: types %s not in world.ttl" % (iri, missing))
        types = order + sorted(gtypes - set(order))
        label = (lits(s, RPG.name) or lits(s, RDFS.label))[0]
        aliases = set(lits(s, RPG.name)) | set(lits(s, RDFS.label)) | set(lits(s, SKOS.altLabel))
        tags = []
        for t in g.objects(s, RPG.hasTag):
            tl = lits(t, SKOS.prefLabel)
            if tl:
                tags.append(tl[0])
        first = x["tags"][0] if x else None
        tags = ([first] if first in tags else []) + sorted(t for t in tags if t != first)
        ents.append(OrderedDict([
            ("iri", iri), ("types", types), ("label", label), ("aliases", sorted(aliases)),
            ("summary", (lits(s, RPG.description) or [""])[0]), ("tags", tags),
        ]))
    ents.sort(key=lambda e: e["iri"])
    return ents


# --------------------------------------------------------------------------- #
#  linking (amol semantics: multi-word case-insensitive, single-word exact case,
#  leftmost-longest, non-overlapping, token-aligned)
# --------------------------------------------------------------------------- #

_TOKEN_RE = re.compile(r"\w+|[^\w\s]")


def build_linker(pairs):
    ci, cs, longest = {}, {}, 1
    for alias, iri in pairs:
        a = alias.strip()
        if len(a) < 3:
            continue
        if " " in a:
            ci.setdefault(a.lower(), set()).add(iri)
        else:
            cs.setdefault(a, set()).add(iri)
        longest = max(longest, len(_TOKEN_RE.findall(a)))
    return ci, cs, longest


def link(text, linker):
    """One leftmost-longest pass over both tables, so the single-word alias "Chain"
    does not also fire inside a matched "Chain Shirt" (amol runs the two tables in
    separate passes)."""
    ci, cs, longest = linker
    spans = [m.span() for m in _TOKEN_RE.finditer(text)]
    hits, i, n = set(), 0, len(spans)
    while i < n:
        found = None
        for j in range(min(n, i + longest) - 1, i - 1, -1):
            frag = text[spans[i][0]:spans[j][1]]
            iris = ci.get(frag.lower()) if j > i else None
            if not iris:
                iris = cs.get(frag) if j == i else None
            if iris:
                found = j
                hits.update(iris)
                break
        i = found + 1 if found is not None else i + 1
    return hits


EMPH_RE = re.compile(r"\*\*\*(.+?)\*\*\*|\*\*(.+?)\*\*|(?<![\w*])\*([^*\n]+?)\*(?![\w*])|(?<![\w_])_([^_\n]+?)_(?![\w_])")


def emphasised_spans(raw):
    return [strip_md(next(g for g in m.groups() if g)) for m in EMPH_RE.finditer(raw)]


# --------------------------------------------------------------------------- #
#  chunking: heading sections, with entries kept whole, then word windows
# --------------------------------------------------------------------------- #

def render_line(raw):
    s = raw.rstrip()
    if not s.strip() or re.match(r"^\s*\|[\s:|-]+\|?\s*$", s):    # blank, or a table rule
        return ""
    m = srdmd.HEAD_RE.match(s)
    if m:
        return srdmd.clean_inline(m.group(2)) + "."
    s = re.sub(r"<[^>]+>", " ", s)
    s = re.sub(r"&[a-z]+;", " ", s)
    s = re.sub(r"^\s*>\s?", "", s)
    s = re.sub(r"^\s*[-•]\s+", "- ", s)
    return strip_md(s)


def iter_blocks(doc, atomic_lines):
    """Yield (heading_path, chapter, first_line, last_line) for every retrieval block."""
    def visit(node):
        if node.level == 1 and node.title in EXCLUDED_CHAPTERS:
            return
        if node.level > 0 and node.line in atomic_lines:
            yield node.path(), node.chapter, node.line, node.end
            return
        if node.level > 0:
            end = node.children[0].line - 1 if node.children else node.end
            yield node.path(), node.chapter, node.line, end
        for c in node.children:
            yield from visit(c)
    yield from visit(doc.root)


def windows(lines, target, overlap):
    """Group rendered lines into windows of about `target` words, never cutting a
    line (a table row, a stat-block field) unless it alone exceeds the target; the
    next window repeats the trailing lines worth about `overlap` words."""
    pieces = []                                     # (source line, text, words)
    for ln, t in lines:
        w = t.split()
        if len(w) <= target:
            pieces.append((ln, t, len(w)))
        else:
            for k in range(0, len(w), target - overlap):
                pieces.append((ln, " ".join(w[k:k + target]), len(w[k:k + target])))
                if k + target >= len(w):
                    break
    out, i = [], 0
    while i < len(pieces):
        j, n = i, 0
        while j < len(pieces) and (n == 0 or n + pieces[j][2] <= target):
            n += pieces[j][2]
            j += 1
        out.append(pieces[i:j])
        if j >= len(pieces):
            break
        k, back = j, 0
        while k - 1 > i and back + pieces[k - 1][2] <= overlap:
            k -= 1
            back += pieces[k][2]
        i = k
    return out


def chunk(doc, atomic_lines, target_tokens, overlap_tokens, min_words):
    target = max(40, int(target_tokens / 1.3))
    overlap = max(0, int(overlap_tokens / 1.3))
    out = []
    for path, chapter, a, b in iter_blocks(doc, atomic_lines):
        lines = []
        for ln in range(a + 1, b + 1):
            t = render_line(doc.lines[ln - 1])
            if t:
                lines.append((ln, t))
        if sum(len(t.split()) for _, t in lines) < min_words:
            continue
        title = path[-1] if path else ""
        for win in windows(lines, target, overlap):
            out.append({"path": path, "chapter": chapter,
                        "text": title + "\n" + "\n".join(t for _, t, _ in win),
                        "first": win[0][0], "last": win[-1][0], "n": sum(w for _, _, w in win)})
    return out


# --------------------------------------------------------------------------- #
#  embedding providers (identical to amol's, so ontorag-mcp embeds queries alike)
# --------------------------------------------------------------------------- #

def l2_normalize(vec):
    n = math.sqrt(sum(x * x for x in vec))
    return [x / n for x in vec] if n else vec


class HashedProvider:
    """Deterministic, dependency-free feature-hashing embedding (word uni+bigrams)."""
    def __init__(self, dim=256):
        self.dim = dim
        self.model = "hashed-bow-v1"

    def embed_one(self, text):
        toks = re.findall(r"[a-z0-9]+", text.lower())
        grams = toks + [toks[i] + "_" + toks[i + 1] for i in range(len(toks) - 1)]
        counts = defaultdict(int)
        for t in grams:
            counts[t] += 1
        vec = [0.0] * self.dim
        for t, c in counts.items():
            h = hashlib.md5(t.encode("utf-8")).digest()
            idx = int.from_bytes(h[:4], "big") % self.dim
            vec[idx] += (1.0 if (h[4] & 1) else -1.0) * (1.0 + math.log(c))
        return l2_normalize(vec)

    def embed(self, texts):
        return [self.embed_one(t) for t in texts]


class OllamaProvider:
    def __init__(self, model="nomic-embed-text", url="http://localhost:11434", batch=32):
        self.model, self.url, self.batch, self.dim = model, url.rstrip("/"), batch, None

    def embed(self, texts):
        out = []
        for i in range(0, len(texts), self.batch):
            payload = json.dumps({"model": self.model, "input": texts[i:i + self.batch]}).encode()
            req = urllib.request.Request(self.url + "/api/embed", data=payload,
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=120) as r:
                vecs = json.loads(r.read().decode())["embeddings"]
            self.dim = self.dim or len(vecs[0])
            out.extend(l2_normalize(v) for v in vecs)
        return out


def write_jsonl(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for blk in iter(lambda: f.read(65536), b""):
            h.update(blk)
    return h.hexdigest()


# --------------------------------------------------------------------------- #
#  main
# --------------------------------------------------------------------------- #

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--corpus", default=os.path.join(ROOT, "..", "dndsrd5.2_markdown"))
    ap.add_argument("--provider", default="hashed", choices=["ollama", "hashed"])
    ap.add_argument("--model", default="nomic-embed-text")
    ap.add_argument("--dim", type=int, default=256, help="vector dim for the hashed provider")
    ap.add_argument("--ollama-url", default=os.environ.get("OLLAMA_URL", "http://localhost:11434"))
    ap.add_argument("--target-tokens", type=int, default=320)
    ap.add_argument("--overlap-tokens", type=int, default=48)
    ap.add_argument("--min-words", type=int, default=3)
    ap.add_argument("--version", default="0.1.0")
    args = ap.parse_args()

    corpus = os.path.abspath(args.corpus)
    md_path = os.path.join(corpus, MD_NAME)
    ttl = os.path.join(ROOT, "ontology", "world.ttl")
    ext = json.load(open(os.path.join(ROOT, "ontology", "_extract", "entities.json"), encoding="utf-8"))
    if ext["source"]["sha256"] != sha256_file(md_path):
        raise SystemExit("the extraction was made from another version of %s: rerun extract_srd.py" % MD_NAME)
    reuse = vocab.committed_reuse()
    xrec = {vocab.entity_iri(e, reuse): e for e in ext["entities"]}
    pages_path = os.path.join(ROOT, "ontology", "_extract", "pages.json")
    pj = json.load(open(pages_path, encoding="utf-8")) if os.path.exists(pages_path) else None
    pkeys = sorted(int(k) for k in (pj or {}).get("lines", {}))

    def page_at(line):
        if not pkeys:
            return None
        i = bisect.bisect_right(pkeys, line) - 1
        return pj["lines"][str(pkeys[i])] if i >= 0 else None

    print("[1/6] ontology -> entity index")
    entities = load_entities(ttl, ext["entities"], reuse)
    by_class = Counter()
    for e in entities:
        by_class[re.split(r"[/#]", e["types"][0])[-1]] += 1
    print("    %d entities" % len(entities))

    print("[2/6] chunking + linking")
    doc = srdmd.load(md_path)
    atomic_lines = {x["lines"][0] for x in ext["entities"] if x["class"] in ATOMIC}
    atomic_lines &= {n.line for n in doc.root.walk() if n.level > 0}
    raw_chunks = chunk(doc, atomic_lines, args.target_tokens, args.overlap_tokens, args.min_words)

    plain, marked = [], []
    for iri, x in xrec.items():
        mode = x.get("link", "alias")
        if mode == "definition":
            continue
        names = [x["label"]] + list(x.get("aliases", []))
        for a in names:
            multi = " " in a.strip()
            if mode == "alias-only" and not multi:
                continue
            if x["class"] in MARKED and not multi:
                marked.append((a, iri))
            else:
                plain.append((a, iri))
    plain_linker = build_linker(plain)
    marked_tbl = defaultdict(set)
    for a, iri in marked:
        marked_tbl[a.lower()].add(iri)
    # definition ranges
    ranges = sorted((x["lines"][0], x["lines"][1], iri) for iri, x in xrec.items())
    starts = [r[0] for r in ranges]

    rank = {c: i for i, c in enumerate(CHAPTER_ORDER)}
    for seq, c in enumerate(raw_chunks):
        c["seq"] = seq
        ents = set()
        lo, hi = c["first"], c["last"]
        k = bisect.bisect_right(starts, hi)
        defined = set()
        for a, b, iri in ranges[:k]:
            if b >= lo:
                defined.add(iri)                    # the chunk is (part of) its definition
        c["defined"] = defined
        ents |= defined
        ents |= link(c["text"], plain_linker)
        raw = "\n".join(doc.lines[lo - 1:hi])
        for span in emphasised_spans(raw):
            ents |= marked_tbl.get(span.lower(), set())
        c["entities"] = sorted(ents)
    # File order (what ontorag-mcp's entity_chunks follows): a chunk that defines a
    # much-mentioned entity comes before the chunks that merely mention it. Sort by the
    # mention count of the most-mentioned entity the chunk defines (descending; a class
    # or subclass, whose range spans a whole chapter, counts only for the chunks of its
    # own heading, not for its features), then
    # by chapter, then by document order.
    mcount = Counter(i for c in raw_chunks for i in c["entities"])
    for c in raw_chunks:
        c["score"] = max((mcount[i] for i in c["defined"]
                          if xrec[i]["class"] not in ("Class", "Subclass")
                          or c["path"] == xrec[i]["heading_path"]), default=0)
    raw_chunks.sort(key=lambda c: (-c["score"], rank.get(c["chapter"], len(rank)), c["seq"]))

    chunks = []
    for c in raw_chunks:
        rec = OrderedDict([("id", "%s::%04d" % (PACK, c["seq"])), ("doc", PACK), ("seq", c["seq"]),
                           ("heading_path", c["path"])])
        p0, p1 = page_at(c["first"]), page_at(c["last"])
        if p0:
            rec["page"] = p0
            if p1 and p1 > p0:
                rec["page_end"] = p1
            rec["page_label"] = str(p0)
        rec["text"] = c["text"]
        rec["n_words"] = c["n"]
        rec["token_est"] = round(c["n"] * 1.3)
        rec["entities"] = c["entities"]
        chunks.append(rec)
    write_jsonl(os.path.join(ROOT, "content", "chunks", PACK + ".jsonl"), chunks)
    linked = sum(1 for c in chunks if c["entities"])
    print("    %d chunks (%d entity-linked)" % (len(chunks), linked))

    mentions = defaultdict(int)
    for c in chunks:
        for i in c["entities"]:
            mentions[i] += 1
    for e in entities:
        if e["iri"] in xrec:
            e["attestedIn"] = [PACK]
            e["definedIn"] = [PACK]
        else:                       # spine (the rule set node)
            e["attestedIn"] = [PACK] if mentions.get(e["iri"]) else []
            e["definedIn"] = []
    write_jsonl(os.path.join(ROOT, "ontology", "entities.jsonl"), entities)
    unlinked = [e["iri"] for e in entities if e["iri"] in xrec and not mentions.get(e["iri"])]
    if unlinked:
        print("    WARNING: %d entities have no chunk: %s" % (len(unlinked), unlinked[:10]))

    # structured fields sidecar (not part of the entity schema, which is closed)
    iri_of = {x["id"]: i for i, x in xrec.items()}
    props = []
    for e in entities:
        x = xrec.get(e["iri"])
        if not x:
            continue
        props.append(OrderedDict([
            ("iri", e["iri"]), ("class", x["class"]), ("label", x["label"]),
            ("properties", x["properties"]),
            ("extraction_id", x["id"]),
            ("relations", {k: [(vocab.SRD52 + t[4:]) if t.startswith("ext:") else iri_of[t] for t in v]
                           for k, v in (x.get("relations") or {}).items() if k != "table_row"}),
            ("heading_path", x["heading_path"]), ("page", x["page"]), ("page_end", x["page_end"]),
            ("source_lines", x["lines"]), ("linked_chunks", mentions.get(e["iri"], 0)),
        ]))
    write_jsonl(os.path.join(ROOT, "ontology", "properties.jsonl"), props)

    print("[3/6] embedding (provider=%s)" % args.provider)
    provider = HashedProvider(args.dim) if args.provider == "hashed" else OllamaProvider(args.model, args.ollama_url)
    vecs = provider.embed([c["text"] for c in chunks])
    write_jsonl(os.path.join(ROOT, "embeddings", "vectors", PACK + ".jsonl"),
                [{"id": c["id"], "vector": [round(v, 6) for v in vec]} for c, vec in zip(chunks, vecs)])
    ent_dir = os.path.join(ROOT, "embeddings", "entities")
    for f in glob.glob(os.path.join(ent_dir, "*.jsonl")):
        os.remove(f)

    def ent_text(e):
        return "%s (%s): %s" % (e["label"], (e.get("tags") or [""])[0], e.get("summary") or "")
    with_sum = [e for e in entities if e.get("summary")]
    evecs = provider.embed([ent_text(e) for e in with_sum])
    shards = defaultdict(list)
    for e, v in zip(with_sum, evecs):
        shards["%s.jsonl" % hashlib.sha1(e["iri"].encode()).hexdigest()[0]].append(
            {"id": e["iri"], "vector": [round(x, 6) for x in v]})
    for name, rows in sorted(shards.items()):
        write_jsonl(os.path.join(ent_dir, name), rows)
    print("    %d chunk vectors, %d entity vectors (dim=%d)" % (len(vecs), len(evecs), provider.dim))

    now = _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat()
    print("[4/6] content/sources.json + books.json")
    try:
        commit = subprocess.run(["git", "-C", corpus, "rev-parse", "HEAD"], stdout=subprocess.PIPE,
                                check=True).stdout.decode().strip()
    except Exception:                      # no git binary: read .git directly
        commit = None
        head = os.path.join(corpus, ".git", "HEAD")
        if os.path.exists(head):
            h = open(head).read().strip()
            if h.startswith("ref: "):
                rf = os.path.join(corpus, ".git", h[5:])
                if os.path.exists(rf):
                    commit = open(rf).read().strip()
                else:
                    packed = os.path.join(corpus, ".git", "packed-refs")
                    for line in (open(packed).read().splitlines() if os.path.exists(packed) else []):
                        if line.endswith(" " + h[5:]):
                            commit = line.split()[0]
            else:
                commit = h
    sources = {PACK: OrderedDict([
        ("title", "System Reference Document 5.2"),
        ("path", MD_NAME),
        ("corpus_repo", CORPUS_REPO),
        ("corpus_commit", commit),
        ("status", "converted"),
        ("srd_version", "5.2"),
        ("license", LICENSE),
        ("attribution", ATTRIBUTION),
        ("sha256", ext["source"]["sha256"]),
        ("bytes", os.path.getsize(md_path)),
        ("chunks", len(chunks)),
        ("concatenation_of", json.load(open(os.path.join(ROOT, "ontology", "_extract", "report.json"),
                                            encoding="utf-8"))["source"]["src_files"]),
        ("page_source", OrderedDict([
            ("file", pj["pdf"]["file"]), ("url", PDF_URL), ("sha256", pj["pdf"]["sha256"]),
            ("pages", pj["pdf"]["pages"]), ("page_label_equals_index", True),
            ("mapping", "ontology/_extract/pages.json (tools/page_map.py)")]) if pj else None),
    ])}
    with open(os.path.join(ROOT, "content", "sources.json"), "w", encoding="utf-8") as f:
        json.dump(sources, f, ensure_ascii=False, indent=2)
    books = {PACK: {"title": "System Reference Document 5.2", "path": MD_NAME, "requires": []}}
    with open(os.path.join(ROOT, "content", "books.json"), "w", encoding="utf-8") as f:
        json.dump(books, f, ensure_ascii=False, indent=2)

    print("[5/6] embeddings/config.json")
    with open(os.path.join(ROOT, "embeddings", "config.json"), "w", encoding="utf-8") as f:
        json.dump({"provider": args.provider, "model": provider.model, "dim": provider.dim,
                   "metric": "cosine", "normalized": True, "input": "chunk.text",
                   "entity_input": "\"<label> (<tags[0]>): <summary>\"",
                   "built_at": now,
                   "note": "Query vectors MUST be produced with this same provider+model and L2-normalized."},
                  f, ensure_ascii=False, indent=2)

    print("[6/6] manifest.json")
    class_doc = OrderedDict()
    for e in entities:
        t = e["types"][0]
        local = re.split(r"[/#]", t)[-1]
        d = class_doc.setdefault(local, OrderedDict([("iri", t), ("count", 0), ("dataset_classes", [])]))
        d["count"] += 1
        x = xrec.get(e["iri"])
        dc = x["class"] if x else "RuleSet"
        if dc not in d["dataset_classes"]:
            d["dataset_classes"].append(dc)
    class_doc = OrderedDict(sorted(class_doc.items()))
    manifest = OrderedDict([
        ("ontorag", "0.1"),
        ("dataset", OrderedDict([
            ("id", "srd52"),
            ("name", "SRD 5.2 — OntoRAG (5e-compatible rules reference)"),
            ("version", args.version), ("license", LICENSE), ("attribution", ATTRIBUTION),
            ("source_repo", CORPUS_REPO), ("built_at", now), ("builder", "tools/build.py")])),
        ("ontology", OrderedDict([
            ("format", "text/turtle"), ("graph", "ontology/world.ttl"),
            ("entity_index", "ontology/entities.jsonl"), ("prefixes", "ontology/prefixes.json"),
            ("properties_index", "ontology/properties.jsonl"),
            ("base_iri", BASE),
            ("aligns_with", [
                {"slug": "rpg", "role": "schema", "namespace": vocab.RPG, "source": vocab.RPG_TTL_URL},
                {"slug": "rpg-srd52", "role": "schema", "extends": "rpg", "namespace": vocab.SRD52,
                 "source": vocab.SRD52_TTL_URL},
                {"slug": "schemaorg", "role": "vocabulary"},
                {"slug": "dublincore", "role": "vocabulary"}, {"slug": "foaf", "role": "vocabulary"}]),
            ("dataset_vocabulary", {"prefix": "srdo", "namespace": vocab.SRDO,
                                    "note": "terms in neither rpg nor rpg-srd52: candidates for the srd52 extension"}),
            ("counts", {"entities": len(entities), "by_type": dict(sorted(by_class.items()))}),
            ("classes", class_doc),
            ("reuse", {"file": "ontology/_extract/reuse.json",
                       "individuals": sum(1 for k in reuse if k != "_broad")}),
            ("extraction", {"method": "deterministic (tools/extract_srd.py), no language model",
                            "report": "ontology/_extract/report.json"}),
            ("provenance", {
                "vocabulary": "https://ontorag.org/provenance#",
                "attested_in": "entities[].attestedIn / orp:attestedIn — packs whose text mentions the entity",
                "defined_in": "entities[].definedIn / orp:definedIn — pack the entity is defined in",
                "mentions": "orp:Mention per entity: SectionSelector (heading path), RFC 5147 line "
                            "fragment on the markdown, PageSelector on the official PDF",
                "graph_block": "tools/provenance.py (regenerable block in world.ttl)"}),
        ])),
        ("content", OrderedDict([
            ("format", "application/x-ndjson"), ("chunks_glob", "content/chunks/*.jsonl"),
            ("sources", "content/sources.json"), ("books", "content/books.json"),
            ("chunking", {"strategy": "heading+entry+window", "target_tokens": args.target_tokens,
                          "overlap_tokens": args.overlap_tokens, "token_heuristic": "words*1.3",
                          "entry_units": sorted(ATOMIC),
                          "file_order": "definition first: chunks sorted by the mention count of the most-mentioned entity they define (desc), then chapter (%s), then document order; seq keeps document order" % " > ".join(CHAPTER_ORDER)}),
            ("pages", {"source": "official SRD 5.2 PDF", "sha256": pj["pdf"]["sha256"] if pj else None,
                       "label_equals_index": True} if pj else None),
            ("counts", {"documents": 1, "chunks": len(chunks), "books": len(books)}),
        ])),
        ("embeddings", OrderedDict([
            ("config", "embeddings/config.json"), ("vectors_glob", "embeddings/vectors/*.jsonl"),
            ("provider", args.provider), ("model", provider.model), ("dim", provider.dim),
            ("metric", "cosine"), ("normalized", True), ("alignment", "by_id"),
            ("counts", {"vectors": len(vecs), "entity_vectors": len(evecs)}),
            ("entity_vectors_glob", "embeddings/entities/*.jsonl")])),
        ("schema", {"manifest": SPEC + "manifest.schema.json", "chunk": SPEC + "chunk.schema.json",
                    "embedding": SPEC + "embedding.schema.json", "entity": SPEC + "entity.schema.json"}),
        ("composition", OrderedDict([
            ("model", "packs"), ("version", "0.1"), ("unit", "source document"),
            ("registry", "content/books.json"), ("dependency", "orp:requires"),
            ("core", [PACK]),
            ("scope", "chunks/vectors are in scope iff their pack is in the selected packs; an entity is "
                      "in scope iff its attestedIn intersects them, or it is a spine entity (definedIn "
                      "empty). For access control use the held packs as they are; for a coherent world, "
                      "close them over orp:requires first. Rules: https://ontorag.org/provenance/#packs"),
            ("tool", "tools/compose.py"), ("counts", {"packs": len(books)})])),
    ])
    with open(os.path.join(ROOT, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    print("\nDone: %d entities, %d chunks, %d vectors (dim=%d, provider=%s)."
          % (len(entities), len(chunks), len(vecs), provider.dim, args.provider))


if __name__ == "__main__":
    main()
