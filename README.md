# srd52-ontorag — SRD 5.2 — OntoRAG (5e-compatible rules reference)

A **reusable, self-describing repository layout** that a retrieval service (an
"OntoRAG" engine such as [ontorag-mcp](https://github.com/openfantasymap/ontorag-mcp))
can clone and immediately use to answer questions about the **System Reference
Document 5.2**, grounded in:

- an **ontology** (a knowledge graph of 1,659 typed entities: spells, monsters, magic
  items, equipment, feats, classes, subclasses, class features, species, backgrounds,
  conditions, rules terms…), aligned with [rpg-schema](https://www.rpg-schema.org/) and
  its SRD 5.2 extension;
- **content** (the SRD text, chunked for retrieval, every chunk linked to the entities it
  defines or mentions, with the page of the official PDF); and
- **embeddings** (vectors for semantic search).

It is built from the markdown conversion
[openfantasymap/dndsrd5.2_markdown](https://github.com/openfantasymap/dndsrd5.2_markdown)
(`../dndsrd5.2_markdown`), following the layout of
[amol-ontorag](https://github.com/openfantasymap/amol-ontorag). **No language model is
used anywhere in the build**: entities are extracted from the structure of the text by
`tools/extract_srd.py`, and everything else is deterministic (rebuilding gives
byte-identical files).

> **OntoRAG = Ontology + RAG.** Plain RAG retrieves text by vector similarity.
> OntoRAG additionally links every chunk to typed entities in a knowledge graph,
> so retrieval can be *graph-aware*: expand a hit to its siblings, filter by
> entity type, or inject structured facts alongside the prose.

---

## Layout (the contract)

```
srd52-ontorag/
├── manifest.json              ← entry point: versions, paths, counts, classes, embedding model
├── ontology/
│   ├── world.ttl              ← the knowledge graph (Turtle): spine + entities + provenance
│   ├── entities.jsonl         ← flat entity index derived from world.ttl (fast load + linking)
│   ├── properties.jsonl       ← structured fields per entity (spell level, CR, rarity…), relations, page
│   ├── prefixes.json          ← namespace prefixes (srd52:, srdo:, rpg:, schema:, …)
│   └── _extract/              ← the deterministic extraction and its audit trail
│       ├── entities.json      ←   extraction output (input of ttl_from_srd.py)
│       ├── report.json        ←   counts, heading fixups, parse failures, warnings, label clashes
│       ├── reuse.json         ←   entities that reuse an individual of the srd52 extension
│       ├── pages.json         ←   markdown line → PDF page map (tools/page_map.py)
│       └── pdf_check.json     ←   type lines that differ between the markdown and the PDF
├── content/
│   ├── sources.json           ← provenance: source file, commit, sha256, licence, attribution, PDF
│   ├── books.json             ← pack registry: one pack, `srd-5.2`
│   └── chunks/srd-5.2.jsonl   ← retrievable text units, each linked to entity IRIs, with pages
├── embeddings/
│   ├── config.json            ← provider, model, dim, metric, normalized
│   ├── vectors/srd-5.2.jsonl  ← {id, vector}, joined to chunks by id
│   └── entities/*.jsonl       ← one vector per entity description (ontorag-mcp `entity`/`fused` modes)
├── docs/                      ← composition notes and the landing page
└── tools/                     ← extract_srd, page_map, verify_pdf, ttl_from_srd, build,
                                 provenance, compose, check, query; build_all.sh runs them in order
```

The layout follows the **OntoRAG dataset format 0.1** (<https://ontorag.org/vocab/#format>);
every record validates against the JSON Schemas at
`https://ontorag.org/vocab/dataset/0.1/` (`tools/check.py`). Provenance, citations and
packs use the **OntoRAG Provenance and Citation Ontology** (`orp:`,
<https://ontorag.org/provenance/>).

The three data layers join on stable ids:

```
chunk.id  ──────────────  embedding.id          (content ↔ vectors)
chunk.entities[]  ──────  entity.iri            (content ↔ ontology)
entity.iri  ────────────  properties.iri        (ontology ↔ structured fields)
```

## Source

- **SRD version: 5.2** (not 5.2.1). The markdown's legal page and README carry the
  SRD 5.2 attribution, and it was converted from `SRD_CC_v5.2.pdf` (April 2025).
  Upstream commit `6a3547c` (15 May 2025); `DND-SRD-5.2-CC.md` is checked to be exactly
  the concatenation of `src/**/*.md`.
- **No page markers** survive in the markdown. Pages are recovered deterministically
  from the official PDF (`SRD_CC_v5.2.pdf`, sha256 `cf18e1f8…bf8aa`, 361 pages, from
  <https://media.dndbeyond.com/compendium-images/srd/5.2/SRD_CC_v5.2.pdf>) by
  `tools/page_map.py`: page texts and markdown lines are reduced to letters and digits
  and matched in order. 2,623 of 2,643 headings, 1,885 of 2,263 table rows and 6,468 of
  6,972 prose lines are located; against the PDF's own table of contents, **446 of 447**
  headings land on the listed page (the miss is the "Animals" chapter title, printed as
  art). Every entity and every chunk has a page. In this PDF the printed page number
  equals the page index. The PDF itself is not stored here; `pages.json` is, so a
  rebuild does not need it.

## Classes (the entity vocabulary)

Each entity has a primary type (`types[0]` in `entities.jsonl`), and `manifest.json`
→ `ontology.classes` lists them with counts. Typing prefers, in order, **rpg-schema
core** (`rpg:`, `http://www.rpg-schema.org/1.0/`), the **SRD 5.2 extension of
rpg-schema** (`srd52:`, `https://www.rpg-schema.org/srd/5.2/`, from
[rpg-schema/dnd-srd-52](https://github.com/rpg-schema/dnd-srd-52)
`public/srd52-rpg-orag.ttl`), and only where neither has a class, this dataset's own
vocabulary (`srdo:`, `https://www.fantasymaps.org/srd52-ontorag/vocab#`).

| primary type | count | what | suggested kind |
|---|---:|---|---|
| `rpg:Spell` | 339 | spell descriptions | spell |
| `rpg:Monster` | 235 | stat blocks, Monsters A–Z | monster |
| `rpg:Animal` | 94 | stat blocks, Animals | monster |
| `srdo:MagicItem` (⊑ `srd52:EquipmentItem`, `rpg:Item`) | 243 | Magic Items A–Z | item |
| `srd52:Weapon` (+ `rpg:Item`) | 38 | weapon table rows | item |
| `srd52:Armor` (+ `rpg:Item`) | 13 | armor table rows, Shield included | item |
| `srd52:Tool` (+ `rpg:Item`) | 25 | artisan's and other tools | item |
| `srd52:EquipmentItem` (+ `rpg:Item`) | 84 | adventuring gear and saddles | item |
| `srdo:Mount` (⊑ `srd52:EquipmentItem`) | 8 | mounts for sale (`srdo:statBlock` → the animal) | item |
| `srdo:Vehicle` (⊑ `srd52:EquipmentItem`) | 12 | drawn, airborne and waterborne vehicles | item |
| `srdo:Poison` (⊑ `srd52:EquipmentItem`) | 14 | sample poisons | item |
| `srd52:Feat` | 17 | Origin, General, Fighting Style, Epic Boon feats | feat |
| `rpg:RuleSetClass` | 12 | classes | class |
| `srdo:Subclass` (⊑ `rpg:RuleSetClass`) | 12 | subclasses | class |
| `srd52:ClassFeature` | 258 | class and subclass features, Metamagic options, Eldritch Invocations | feat |
| `srd52:Species` | 9 | species | species |
| `srd52:Background` | 4 | backgrounds | background |
| `rpg:Condition` | 15 | glossary entries tagged [Condition] | condition |
| `rpg:Action` | 13 | glossary actions (Attack, Dash, …, Opportunity Attacks) | rule |
| `srd52:ActionType` | 3 | Action, Bonus Action, Reaction | rule |
| `rpg:Tracker` | 5 | Hit Points, Temporary Hit Points, Armor Class, Heroic Inspiration, Experience Points | rule |
| `srd52:AbilityCheck`, `srd52:SavingThrowRoll`, `srd52:AttackRoll` | 1, 2, 1 | Ability Check, Saving Throw, Death Saving Throw, Attack Roll | rule |
| `srd52:SenseType` | 4 | Blindsight, Darkvision, Tremorsense, Truesight | rule |
| `srdo:RuleTerm` (⊑ `schema:DefinedTerm`) | 130 | the other glossary entries, weapon properties and masteries | rule |
| `srd52:AbilityScore` | 6 | the six abilities | rule |
| `srd52:Skill` | 18 | skills (`srd52:defaultsToAbility`) | rule |
| `srd52:DamageType` | 13 | damage types | rule |
| `srdo:Language` | 19 | standard and rare languages | other |
| `srdo:Trap` | 8 | example traps | other |
| `srdo:Contagion` (⊑ `rpg:State`) | 3 | magical contagions | condition |
| `rpg:RuleSet` | 1 | the SRD itself (`srd52:SRD52`) | other |

`tags` (via `rpg:hasTag`) add the facets: the class label first ("Spell", "Magic Item",
"Monster"…), then school and level, rarity and category, creature type, CR and size,
feat category, owning class, and so on.

**Reused individuals.** The extension already defines 91 of these entities — the six
ability scores, 18 skills, 13 conditions, 12 actions plus Opportunity Attack, the three
action types, five trackers, four roll definitions, nine species, four backgrounds,
twelve classes, the Alert and Savage Attacker feats and the Rage and Arcane Recovery
features — and the dataset uses their IRIs (`https://www.rpg-schema.org/srd/5.2/Prone`,
…) rather than minting its own; the match (by type and name, plus five glossary
entries matched by hand) is recorded in `ontology/_extract/reuse.json`. The extension's
generic *Extra Attack* and *Spellcasting* features are linked from each class's own
feature with `skos:broadMatch`; its *Magic Initiate (Cleric)* / *(Wizard)* from the
single *Magic Initiate* feat with `skos:narrowMatch`. All other entities live under
`https://www.fantasymaps.org/srd52-ontorag/id/<kind>/<name>` (e.g. `…/id/spell/fireball`).

**Labels.** `label` is the SRD's name. When two entities of different classes share a
name (Shield the spell and the armor, Light, Darkness, Acid, Halfling, Orc, the per-class
features…), each also gets a qualified alias such as `Shield (Spell)` or
`Expertise (Rogue)`, so `get_entity("Shield (Spell)")` resolves; 32 names clash.

## Structured fields and relations

`ontology/properties.jsonl` has one record per entity with `properties` (the fields of
the entry, typed), `relations` (IRIs), `heading_path`, `page`, `page_end` and the source
lines. The same data is in `world.ttl`:

- **spells**: level (0 = cantrip), school, classes, casting time, ritual, range,
  components, material, duration, concentration, higher-level and cantrip-upgrade
  flags; `srdo:onSpellListOf` → class;
- **monsters**: size, creature type and type tags, alignment, AC, HP and hit dice, speed,
  initiative, the six ability scores with modifiers and saves, skills, senses, languages,
  immunities, resistances, vulnerabilities, gear, CR, XP (and XP in lair), proficiency
  bonus;
- **magic items**: category and detail, rarity (text and list), attunement and by whom;
- **weapons / armor / gear / tools**: damage (`srd52:hasDieExpression`), damage type
  (`srd52:hasDamageType`), properties, mastery, range (`srd52:hasNormalRange`,
  `srd52:hasLongRange`), weight, cost, AC, Strength, Stealth, don/doff time, tool ability,
  utilize and craft;
- **feats**: category, prerequisite, repeatable; **backgrounds**: ability scores, feat
  (`srd52:grantsFeat`), skills (`srd52:grantsSkill`), tool
  (`srd52:grantsToolProficiency`), equipment; **species**: creature type, size, speed,
  traits; **classes**: core traits, `srd52:grantsSavingThrowProficiency`,
  `srd52:grantsFeature` → each feature (with `srd52:availableAtLevel`);
  **subclasses**: `srdo:subclassOf`.

## Dataset vocabulary (`srdo:`): candidates for the srd52 extension

Neither rpg-schema nor its SRD 5.2 extension has these, so they are minted in
`https://www.fantasymaps.org/srd52-ontorag/vocab#` and flagged as **candidates for the
srd52 extension**:

- classes `srdo:MagicItem`, `srdo:Mount`, `srdo:Vehicle`, `srdo:Poison` (all ⊑
  `srd52:EquipmentItem`, `rpg:Item`), `srdo:Subclass` (⊑ `rpg:RuleSetClass`),
  `srdo:Contagion` (⊑ `rpg:State`), `srdo:RuleTerm`, `srdo:Language`, `srdo:Trap` (⊑
  `schema:DefinedTerm`);
- relations `srdo:onSpellListOf`, `srdo:subclassOf`, `srdo:optionOf` (Metamagic options,
  Eldritch Invocations), `srdo:statBlock` (mount → animal);
- `srdo:headingPath`, `srdo:page`, and one datatype property per structured field
  (`srdo:castingTime`, `srdo:cr`, `srdo:rarity`, `srdo:strScore`, …), declared in the
  generated block of `world.ttl`.

Where rpg-schema has no `…DefinedInRuleSet` property for a class (monsters,
backgrounds, the `schema:DefinedTerm` classes), entities link to the rule set with
`schema:inDefinedTermSet`, the property the rpg ones are declared compatible with.
`rpg:CoreRuleSet` is an `rpg:RuleSetType` individual, so the SRD is `srd52:SRD52 a
rpg:RuleSet ; rpg:ruleSetType rpg:CoreRuleSet`. It has no `rpg:publisher`: the SRD's
legal notice asks that no attribution to its publisher be added beyond the attribution
statement, which is carried in `dc:rights`. Every `rpg:` and `srd52:` term used is
checked against the two schema files by `tools/check.py` (CI).

Note: the extension file binds `orag:` to `https://www.ontorag.org/vocab#`, while the
OntoRAG vocabulary's namespace is `https://ontorag.org/vocab#` (no `www`). This dataset
uses `orp:` for provenance and no `orag:` terms, so it is unaffected.

## Chunking and linking

- **Units.** The document is split along headings, but an *entry* — a spell, a monster
  stat block, a magic item, a feat, a background, a species, a glossary entry, a tool, a
  piece of gear, a poison, a trap, a contagion, a class feature — is kept whole, its
  subsections inline ("Actions.", "Legendary Actions."). Units longer than 320 tokens are
  windowed with a 48-token overlap, never cutting a line (a table row, a stat-block
  field). Each chunk's text starts with its heading. The "Legal Information" page is not
  chunked; its text is in `LICENSE.md`.
- **Links.** A chunk is linked to every entity whose definition it is part of (by source
  line range: a class links all its chunks, a weapon the chunk holding its table row),
  and to entities it mentions: multi-word names case-insensitively, single-word names
  in exact case, leftmost-longest in a single pass (so "Chain Shirt" does not also
  match "Chain"). Single-word spell, magic-item and monster names are matched only where
  the SRD marks them up (italic spells and items, bold creatures), so the spell *Light*
  is not linked to every "Light weapon". Languages, class features and mounts are linked
  only to their own definition; damage types only as "Fire damage" etc.
- **File order.** ontorag-mcp's `entity_chunks` returns an entity's chunks in file order,
  so chunks are written definition-first: sorted by the mention count of the most
  mentioned entity they define (a class counts only for its own heading's chunks), then
  by chapter, then by document order; `seq` and the id keep document order.
- **Pages.** Every chunk has `page` (and `page_end` when it crosses a page) and
  `page_label`.

## Packs

**One pack, `srd-5.2`** (`content/books.json`, the core root). The SRD is one document
under one licence that every consumer holds in full, so access-scoping by part would
gain nothing, and the parts are not independent (spells, monsters and items all rest on
the rules glossary). Narrowing retrieval to spells or monsters is a job for the entity
types. A single pack is also the right unit for composition: future open 5e-compatible
packs can declare `requires: ["srd-5.2"]`. See [`docs/composition.md`](docs/composition.md).

## Provenance

`world.ttl` ends with an `orp:` block (`tools/provenance.py`): the `orp:Source`, two
`orp:SourceFile`s (the markdown and the official PDF, by sha256), the `orp:Pack`, the
`orp:SpinePack`, `orp:attestedIn`/`orp:definedIn` for every entity, and one
`orp:Mention` per entity for its defining passage, with an `orp:SectionSelector`
(heading path), an RFC 5147 `line=` fragment and an `oa:TextQuoteSelector` on the
markdown, and an `orp:PageSelector` plus an RFC 3778 `page=` fragment on the PDF, e.g.
*"System Reference Document 5.2, p. 131, Spells › Spell Descriptions › F Spells ›
Fireball"*.

## Embeddings

No ollama server was reachable on the build host (the local `ollama` container was in a
broken state), so this build uses the dependency-free **`hashed`** provider
(`hashed-bow-v1`, 256 dimensions, word uni- and bigrams): lexical, deterministic, and
reproduced exactly by ontorag-mcp at query time. `ontology` retrieval needs no
embeddings at all, and `fused` combines it with the entity vectors. To rebuild with real
semantic vectors:

```bash
PROVIDER=ollama tools/build_all.sh      # nomic-embed-text at $OLLAMA_URL (default localhost:11434)
```

## Build

```bash
pip install rdflib jsonschema
tools/build_all.sh ../dndsrd5.2_markdown [path/to/SRD_CC_v5.2.pdf]
python3 tools/check.py        # Turtle parses, rpg/srd52 terms exist, JSON Schemas, alignment
python3 tools/query.py "What does the Prone condition do?"
```

With the PDF, the page map and the PDF check are recomputed; without it the committed
`pages.json` and `pdf_check.json` are used. Docker: `docker compose run --rm build`.

## Known source issues (reported, not guessed)

- **Markdown vs PDF**: `tools/verify_pdf.py` compares the 928 type lines of spells,
  monsters, magic items and feats with the PDF; **34 monster type lines differ**, almost
  all sizes (Tiny creatures given as Small, "Medium or Small" given as Small, swarms'
  "Medium Swarm of Tiny Beasts" given as "Medium Beast") and dropped type tags
  ("Humanoid (Wizard)", "Monstrosity (Lycanthrope)"). The markdown's monsters came from
  another conversion (see its README). These entities keep the markdown's values and
  carry `type_line_differs_from_pdf: true`; the list, with the PDF's line where one could
  be found, is in `ontology/_extract/pdf_check.json`. Spells, magic items and feats all
  match.
- **No parse failures.** Six headings had the wrong level in the markdown and are
  corrected by an explicit table in `tools/srdmd.py` (Soldier, Freezing Sphere, three
  class features, one "As a Multiclass Character"); one spell field has stray characters
  in the source (`kj**Duration:**`, Freedom of Movement); twelve "Level 3: <Class>
  Subclass" placeholders and two upkeep rows (feed, stabling) are skipped by rule. All of
  it is listed in `ontology/_extract/report.json`.

## License

The described **content** is the System Reference Document 5.2, licensed under
**[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/legalcode)**. The chunks,
entity summaries, structured fields and embeddings are derivatives and are distributed
under the same licence, with this attribution:

> This work includes material from the System Reference Document 5.2 ("SRD 5.2") by
> Wizards of the Coast LLC, available at https://www.dndbeyond.com/srd. The SRD 5.2 is
> licensed under the Creative Commons Attribution 4.0 International License, available
> at https://creativecommons.org/licenses/by/4.0/legalcode.

This dataset is compatible with fifth edition; it is not affiliated with or endorsed by
the SRD's publisher. The structure, schemas and tooling are provided as a sample you may
reuse freely. See [`LICENSE.md`](LICENSE.md).
