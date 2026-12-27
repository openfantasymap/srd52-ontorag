# License

## Described content (chunks, entities, fields & embeddings)

This dataset is **derived** from the System Reference Document 5.2, through its markdown
conversion <https://github.com/openfantasymap/dndsrd5.2_markdown>. The chunk text in
`content/chunks/`, the entity summaries and structured fields in `ontology/`, and the
embeddings in `embeddings/` are derivatives of the SRD 5.2 and are distributed under the
**Creative Commons Attribution 4.0 International License (CC BY 4.0)**,
<https://creativecommons.org/licenses/by/4.0/legalcode>, with this attribution:

> This work includes material from the System Reference Document 5.2 ("SRD 5.2") by
> Wizards of the Coast LLC, available at https://www.dndbeyond.com/srd. The SRD 5.2 is
> licensed under the Creative Commons Attribution 4.0 International License, available
> at https://creativecommons.org/licenses/by/4.0/legalcode.

Changes: the text was converted from PDF to markdown upstream; here it is split into
chunks, stripped of markdown markup, and summarised into structured fields by a
deterministic extractor. Per-document provenance and checksums are recorded in
[`content/sources.json`](content/sources.json).

The SRD's legal page reads, in part: "Please do not include any other attribution to
Wizards or its parent or affiliates other than that provided above. You may, however,
include a statement on your work indicating that it is 'compatible with fifth edition'
or '5E compatible.'" Section 5 of CC BY 4.0 includes a Disclaimer of Warranties and
Limitation of Liability. This is an unofficial work, compatible with fifth edition, and
is not endorsed by the SRD's publisher.

## Structure, schemas & tooling

The repository **layout**, the ontology mapping in `ontology/world.ttl` (its spine and
the `srdo:` vocabulary), and the scripts in `tools/` are provided as a reusable sample
(adapted from openfantasymap/amol-ontorag). You may use, modify and redistribute them
freely.
