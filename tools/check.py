#!/usr/bin/env python3
"""
check.py — validate the dataset (run in CI and before every commit).

  1. ontology/world.ttl parses (rdflib);
  2. every rpg: term it uses is defined in rpg-schema.ttl, and every srd52: term
     (class, property or reused individual) in the SRD 5.2 extension
     srd52-rpg-orag.ttl — a term is "defined" when it is the subject of a triple
     in that file;
  3. every record validates against the OntoRAG dataset 0.1 JSON Schemas
     (manifest, entity, chunk, embedding), read from --schemas or fetched from
     https://ontorag.org/vocab/dataset/0.1/;
  4. chunk <-> vector ids align, vector dims match the manifest, and every
     chunk -> entity link resolves.

    python3 tools/check.py [--rpg rpg-schema.ttl] [--srd52 srd52-rpg-orag.ttl] [--schemas DIR]

Paths default to the RPG_SCHEMA_TTL / SRD52_EXT_TTL / ONTORAG_SCHEMAS environment
variables, then to sibling checkouts; URLs are fetched when no file is found.
"""
import argparse
import glob
import json
import os
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import vocab  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SPEC = "https://ontorag.org/vocab/dataset/0.1/"


def fetch(url):
    with urllib.request.urlopen(url, timeout=60) as r:
        return r.read().decode("utf-8")


def load_graph(path_or_url):
    from rdflib import Graph
    g = Graph()
    if path_or_url.startswith("http"):
        g.parse(data=fetch(path_or_url), format="turtle")
    else:
        g.parse(path_or_url, format="turtle")
    return g


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rpg", default=vocab.rpg_ttl() or vocab.RPG_TTL_URL)
    ap.add_argument("--srd52", default=vocab.srd52_ttl() or vocab.SRD52_TTL_URL)
    ap.add_argument("--schemas", default=os.environ.get("ONTORAG_SCHEMAS") or
                    next((p for p in (os.path.join(ROOT, "..", "vocab", "dataset", "0.1"),) if os.path.isdir(p)), None))
    args = ap.parse_args()
    errors = []

    from rdflib import URIRef
    print("[1/4] world.ttl parses")
    world = load_graph(os.path.join(ROOT, "ontology", "world.ttl"))
    print("    %d triples" % len(world))

    print("[2/4] rpg: and srd52: terms exist (rpg: %s; srd52: %s)" % (args.rpg, args.srd52))
    defined = {}
    for ns, src in ((vocab.RPG, args.rpg), (vocab.SRD52, args.srd52)):
        g = load_graph(src)
        defined[ns] = {str(s) for s in g.subjects() if str(s).startswith(ns)}
    used = {}
    for s, p, o in world:
        for t in (s, p, o):
            if isinstance(t, URIRef):
                for ns in defined:
                    if str(t).startswith(ns):
                        used.setdefault(ns, set()).add(str(t))
    for ns, terms in used.items():
        missing = sorted(terms - defined[ns])
        print("    %s: %d terms used, %d undefined" % (ns, len(terms), len(missing)))
        for m in missing:
            errors.append("undefined term %s" % m)

    print("[3/4] JSON Schemas (%s)" % (args.schemas or SPEC))
    try:
        import jsonschema
    except ImportError:
        raise SystemExit("pip install jsonschema")

    def schema(name):
        if args.schemas:
            return json.load(open(os.path.join(args.schemas, name), encoding="utf-8"))
        return json.loads(fetch(SPEC + name))
    manifest = json.load(open(os.path.join(ROOT, "manifest.json"), encoding="utf-8"))
    checks = [("manifest.schema.json", [manifest]),
              ("entity.schema.json", [json.loads(l) for l in open(os.path.join(ROOT, manifest["ontology"]["entity_index"]), encoding="utf-8")])]
    chunks = [json.loads(l) for f in sorted(glob.glob(os.path.join(ROOT, manifest["content"]["chunks_glob"])))
              for l in open(f, encoding="utf-8")]
    vecs = [json.loads(l) for f in sorted(glob.glob(os.path.join(ROOT, manifest["embeddings"]["vectors_glob"])))
            for l in open(f, encoding="utf-8")]
    evecs = [json.loads(l) for f in sorted(glob.glob(os.path.join(ROOT, manifest["embeddings"]["entity_vectors_glob"])))
             for l in open(f, encoding="utf-8")]
    checks += [("chunk.schema.json", chunks), ("embedding.schema.json", vecs + evecs)]
    for name, recs in checks:
        v = jsonschema.Draft7Validator(schema(name))
        bad = 0
        for r in recs:
            for err in v.iter_errors(r):
                bad += 1
                if bad <= 5:
                    errors.append("%s: %s (%s)" % (name, err.message[:200], r.get("id") or r.get("iri") or ""))
        print("    %-22s %5d records, %d errors" % (name, len(recs), bad))

    print("[4/4] alignment")
    ents = {e["iri"] for e in checks[1][1]}
    dim = manifest["embeddings"]["dim"]
    if [c["id"] for c in chunks] != [v["id"] for v in vecs]:
        errors.append("chunk and vector ids differ (or are not in the same order)")
    if any(len(v["vector"]) != dim for v in vecs + evecs):
        errors.append("a vector does not have dim %d" % dim)
    dangling = sum(1 for c in chunks for i in c.get("entities", []) if i not in ents)
    if dangling:
        errors.append("%d dangling chunk -> entity links" % dangling)
    if len({c["id"] for c in chunks}) != len(chunks):
        errors.append("duplicate chunk ids")
    print("    %d chunks, %d vectors, %d entity vectors, dim %d" % (len(chunks), len(vecs), len(evecs), dim))

    for e in errors:
        print("  ERROR:", e)
    print("OK" if not errors else "FAILED (%d errors)" % len(errors))
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
