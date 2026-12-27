#!/usr/bin/env python3
"""
vocab.py — how the dataset is typed: rpg-schema core, its SRD 5.2 extension, and
the few dataset terms neither has.

  rpg:    http://www.rpg-schema.org/1.0/            rpg-schema core (rpg-schema.ttl)
  srd52:  https://www.rpg-schema.org/srd/5.2/       the SRD 5.2 extension of rpg-schema
                                                    (rpg-schema/dnd-srd-52, public/srd52-rpg-orag.ttl)
  srdo:   https://www.fantasymaps.org/srd52-ontorag/vocab#
                                                    this dataset's own terms: candidates for
                                                    the srd52 extension
  instances: https://www.fantasymaps.org/srd52-ontorag/id/<kind>/<name>

Individuals the extension already defines (abilities, skills, conditions, actions,
species, backgrounds, classes, a few feats and features, trackers, rolls, action
types) are reused by IRI: `resolve_reuse()` matches them by type and name, and the
match is written to ontology/_extract/reuse.json so the build is reproducible
without the extension file at hand.
"""
import json
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = "https://www.fantasymaps.org/srd52-ontorag/id/"
RPG = "http://www.rpg-schema.org/1.0/"
SRD52 = "https://www.rpg-schema.org/srd/5.2/"
SRDO = "https://www.fantasymaps.org/srd52-ontorag/vocab#"
RULESET = SRD52 + "SRD52"           # the rule set individual of the extension

RPG_TTL_URL = "https://raw.githubusercontent.com/rpg-schema/rpg-schema.github.io/refs/heads/main/src/data/rpg-schema.ttl"
SRD52_TTL_URL = "https://raw.githubusercontent.com/rpg-schema/dnd-srd-52/main/public/srd52-rpg-orag.ttl"


def default_path(env, *cands):
    if os.environ.get(env):
        return os.environ[env]
    for c in cands:
        if os.path.exists(c):
            return c
    return None


def rpg_ttl():
    return default_path("RPG_SCHEMA_TTL", os.path.join(ROOT, "..", "rpg-schema.ttl"), "/srv/ofm/rpg-schema.ttl")


def srd52_ttl():
    return default_path("SRD52_EXT_TTL", os.path.join(ROOT, "..", "rpg-schema-ext", "srd52-rpg-orag.ttl"),
                        "/srv/ofm/rpg-schema-ext/srd52-rpg-orag.ttl")


# extraction class -> (types, primary first; "defined in" property)
# A type in srdo: is a dataset term (candidate for the extension); see README.
CLASS_MAP = {
    "Spell":        (["rpg:Spell"], "rpg:capabilityDefinedInRuleSet"),
    "Monster":      (["rpg:Monster"], "schema:inDefinedTermSet"),        # rpg:Animal for "Animals"
    "MagicItem":    (["srdo:MagicItem", "srd52:EquipmentItem", "rpg:Item"], "rpg:itemDefinedInRuleSet"),
    "Weapon":       (["srd52:Weapon", "rpg:Item"], "rpg:itemDefinedInRuleSet"),
    "Armor":        (["srd52:Armor", "rpg:Item"], "rpg:itemDefinedInRuleSet"),
    "Tool":         (["srd52:Tool", "rpg:Item"], "rpg:itemDefinedInRuleSet"),
    "Gear":         (["srd52:EquipmentItem", "rpg:Item"], "rpg:itemDefinedInRuleSet"),
    "Mount":        (["srdo:Mount", "srd52:EquipmentItem", "rpg:Item"], "rpg:itemDefinedInRuleSet"),
    "Vehicle":      (["srdo:Vehicle", "srd52:EquipmentItem", "rpg:Item"], "rpg:itemDefinedInRuleSet"),
    "Poison":       (["srdo:Poison", "srd52:EquipmentItem", "rpg:Item"], "rpg:itemDefinedInRuleSet"),
    "Feat":         (["srd52:Feat"], "rpg:capabilityDefinedInRuleSet"),
    "ClassFeature": (["srd52:ClassFeature"], "rpg:capabilityDefinedInRuleSet"),
    "Class":        (["rpg:RuleSetClass"], "rpg:classDefinedInRuleSet"),
    "Subclass":     (["srdo:Subclass", "rpg:RuleSetClass"], "rpg:classDefinedInRuleSet"),
    "Species":      (["srd52:Species"], "rpg:raceDefinedInRuleSet"),
    "Background":   (["srd52:Background"], "schema:inDefinedTermSet"),
    "Condition":    (["rpg:Condition"], "rpg:stateDefinedInRuleSet"),
    "Contagion":    (["srdo:Contagion", "rpg:State"], "rpg:stateDefinedInRuleSet"),
    "RuleTerm":     (["srdo:RuleTerm"], "schema:inDefinedTermSet"),       # see rule_term_types()
    "Language":     (["srdo:Language"], "schema:inDefinedTermSet"),
    "Skill":        (["srd52:Skill"], "rpg:capabilityDefinedInRuleSet"),
    "Ability":      (["srd52:AbilityScore"], "rpg:definedInRuleSet"),
    "DamageType":   (["srd52:DamageType"], "schema:inDefinedTermSet"),
    "Trap":         (["srdo:Trap"], "schema:inDefinedTermSet"),
}

SENSES = {"Blindsight", "Darkvision", "Tremorsense", "Truesight"}


def types_for(e):
    """(types, defined-in property) for an extraction record."""
    types, defined = CLASS_MAP[e["class"]]
    types = list(types)
    if e["class"] == "Monster" and e["properties"].get("chapter") == "Animals":
        types = ["rpg:Animal"]
    if e["class"] == "RuleTerm":
        tag = e["properties"].get("glossary_tag")
        if tag == "Action":
            return ["rpg:Action"], "rpg:capabilityDefinedInRuleSet"
        if e["label"] in SENSES:
            return ["srd52:SenseType"], "schema:inDefinedTermSet"
    return types, defined


# Glossary entries that are extension individuals without an schema:name to match on.
MANUAL_REUSE = {
    "rule/ability-check": "AbilityCheckRoll",
    "rule/saving-throw": "SavingThrowRollDef",
    "rule/attack-roll": "AttackRollDef",
    "rule/death-saving-throw": "DeathSavingThrow",
    "rule/opportunity-attacks": "OpportunityAttack",
}


def resolve_reuse(entities, ext_path):
    """Match extraction records to individuals of the extension, by type and name.
    Returns {extraction id: {"iri": …, "types": [curie…]}} and a list of notes."""
    from rdflib import Graph, RDF, URIRef, Namespace
    g = Graph()
    g.parse(ext_path, format="turtle")
    S = Namespace("https://schema.org/")
    by_type = {}
    for s, t in g.subject_objects(RDF.type):
        if not str(s).startswith(SRD52):
            continue
        for n in g.objects(s, S.name):
            by_type.setdefault(str(t), {}).setdefault(str(n).lower(), []).append(str(s))

    def curie(iri):
        for p, ns in (("rpg", RPG), ("srd52", SRD52)):
            if iri.startswith(ns):
                return "%s:%s" % (p, iri[len(ns):])
        return iri

    want = {   # extraction class -> extension types whose individuals it may reuse
        "Ability": [SRD52 + "AbilityScore"], "Skill": [SRD52 + "Skill"],
        "Condition": [RPG + "Condition"], "Species": [SRD52 + "Species"],
        "Background": [SRD52 + "Background"], "Class": [RPG + "RuleSetClass"],
        "Feat": [SRD52 + "Feat"], "ClassFeature": [SRD52 + "ClassFeature"],
        "RuleTerm": [RPG + "Action", RPG + "Tracker", SRD52 + "ActionType"],
    }
    label_count = {}
    for e in entities:
        label_count[(e["class"], e["label"].lower())] = label_count.get((e["class"], e["label"].lower()), 0) + 1
    out, notes = {}, []
    for e in entities:
        if e["id"] in MANUAL_REUSE:
            iri = SRD52 + MANUAL_REUSE[e["id"]]
            if (URIRef(iri), None, None) in g:
                out[e["id"]] = {"iri": iri, "types": sorted(curie(str(t)) for t in g.objects(URIRef(iri), RDF.type)),
                                "match": "manual"}
            continue
        for t in want.get(e["class"], []):
            names = [e["label"].lower()]
            if t == SRD52 + "Feat":
                names.append(e["label"].lower())
            if t == SRD52 + "ActionType":
                names = [{"action": "action", "bonus action": "bonus action", "reaction": "reaction"}.get(names[0], "~")]
            hits = by_type.get(t, {}).get(names[0], [])
            if len(hits) == 1:
                if e["class"] == "ClassFeature" and label_count[(e["class"], names[0])] > 1:
                    notes.append("%s: extension individual %s is generic (the SRD has one per class); "
                                 "linked with skos:broadMatch instead" % (e["id"], hits[0]))
                    out.setdefault("_broad", {}).setdefault(e["id"], hits[0])
                    break
                out[e["id"]] = {"iri": hits[0], "types": [curie(t)], "match": "name"}
                break
    return out, notes


def load_reuse(entities, path=None):
    """Reuse map from the extension (refreshing ontology/_extract/reuse.json), or from
    the committed reuse.json when the extension file is not available."""
    rj = os.path.join(ROOT, "ontology", "_extract", "reuse.json")
    ext = path or srd52_ttl()
    if ext and os.path.exists(ext):
        import hashlib
        reuse, notes = resolve_reuse(entities, ext)
        sha = hashlib.sha256(open(ext, "rb").read()).hexdigest()
        with open(rj, "w", encoding="utf-8") as f:
            json.dump({"extension": {"url": SRD52_TTL_URL, "sha256": sha}, "notes": notes,
                       "reuse": reuse}, f, ensure_ascii=False, indent=1, sort_keys=True)
        return reuse
    if os.path.exists(rj):
        return json.load(open(rj, encoding="utf-8"))["reuse"]
    raise SystemExit("neither the srd52 extension TTL nor ontology/_extract/reuse.json is available")


def entity_iri(e, reuse):
    r = reuse.get(e["id"])
    return r["iri"] if r else BASE + e["id"]


def curie_to_iri(c):
    p, local = c.split(":", 1)
    return {"rpg": RPG, "srd52": SRD52, "srdo": SRDO, "schema": "https://schema.org/"}[p] + local


def committed_reuse():
    rj = os.path.join(ROOT, "ontology", "_extract", "reuse.json")
    return json.load(open(rj, encoding="utf-8"))["reuse"]


def ordered_types(e, reuse):
    """Type CURIEs of an entity, primary (most specific) first: the extension's own
    typing for a reused individual, then the dataset's (tools/vocab.CLASS_MAP)."""
    types, defined = types_for(e)
    r = reuse.get(e["id"])
    if r:
        types = r["types"] + [t for t in types if t not in r["types"]]
    return types, defined
