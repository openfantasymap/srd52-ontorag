# Composition model (packs)

This dataset follows the OntoRAG pack model (<https://ontorag.org/provenance/#packs>),
with a single pack.

- **Pack `srd-5.2`** — the whole System Reference Document 5.2, registered in
  [`../content/books.json`](../content/books.json) as
  `{title, path, requires: []}`. It is the core (a root: it requires nothing). Its chunks
  are in `content/chunks/srd-5.2.jsonl`, its vectors in `embeddings/vectors/srd-5.2.jsonl`;
  in the graph it is an `orp:Pack` of the `orp:Source` "System Reference Document 5.2",
  whose two `orp:SourceFile`s are the markdown and the official PDF.
- **Spine** — the `orp:SpinePack`: the rule-set node `srd52:SRD52`, the only entity with
  an empty `definedIn`. Every other entity has `definedIn` = `attestedIn` = `["srd-5.2"]`.

## Why one pack

Packs exist for access scope (what a consumer holds) and for composition (building a
coherent world from sources). The SRD is one document under one open licence that
every consumer holds in full, so splitting it by chapter would scope nothing; its parts
also depend on each other in every direction (spells cite conditions and creatures,
monsters cite spells and gear, items cite spells and monsters), so per-chapter packs
would all require each other. Retrieval narrowed to spells or monsters is done with the
entity types instead (`types[0]`, `tags`).

The pack is the unit other open, fifth-edition-compatible datasets build on: a pack of
their own with `requires: ["srd-5.2"]` composes with this one (`compose.py --packs
<theirs>` pulls this core in; `--no-closure` gives access scope).

## Tooling

```bash
python3 tools/compose.py --validate          # registry DAG, provenance slugs, chunk links
python3 tools/compose.py --packs srd-5.2     # the (only) composition
```
