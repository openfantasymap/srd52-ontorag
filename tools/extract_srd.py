#!/usr/bin/env python3
"""
extract_srd.py — deterministic entity extraction from the SRD 5.2 markdown.

No language model is involved. Every entity comes from a recognisable structure of
the source: a heading followed by its type line (spells, monsters, magic items,
feats), a heading with labelled fields (backgrounds, species, tools), a table row
(weapons, armor, gear, mounts, vehicles, languages, skills, damage types), a
glossary entry, or a class-feature heading ("Level N: Name"). Whatever looks like an
entry but does not parse is written to the report as a parse failure, never guessed.

    python3 tools/extract_srd.py --corpus ../dndsrd5.2_markdown

Reads   <corpus>/DND-SRD-5.2-CC.md (checked against the concatenation of src/**/*.md)
        ontology/_extract/pages.json   (optional; from tools/page_map.py)
Writes  ontology/_extract/entities.json  — the extraction (input to ttl_from_srd.py)
        ontology/_extract/report.json    — counts, fixups, parse failures, warnings
"""
import argparse
import glob
import hashlib
import json
import os
import re
import sys
from collections import Counter, OrderedDict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import srdmd  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MD_NAME = "DND-SRD-5.2-CC.md"

# --------------------------------------------------------------------------- #
#  helpers
# --------------------------------------------------------------------------- #

def slug(s):
    s = s.lower().replace("'", "").replace("’", "").replace("+", "plus")
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")


def strip_md(s):
    s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s)
    s = s.replace("***", "").replace("**", "").replace("__", "")
    s = re.sub(r"(?<![\w*])\*([^*\n]+?)\*", r"\1", s)
    s = re.sub(r"(?<![\w_])_([^_\n]+?)_(?![\w])", r"\1", s)
    s = s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    s = s.replace(" ", " ").replace("\\*", "*")
    s = re.sub(r"(?<=[.:!?])_(?=\s|$)", "", s)          # "**Name._**" typos in the source
    return re.sub(r"[ \t]+", " ", s).strip()


def nonblank(lines):
    return [l for l in lines if l.strip()]


def first_sentences(text, limit=320):
    """The opening of a prose paragraph, cut at a sentence end (or a word) near `limit`."""
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    m = list(re.finditer(r"[.!?](?=\s)", cut))
    if m and m[-1].end() > limit * 0.4:
        return cut[:m[-1].end()]
    return cut.rsplit(" ", 1)[0] + " …"


FIELD_RE = re.compile(r"^\s*(?:[-•]\s*)?\*\*_?([^*:]+?)_?(?::\*\*|\*\*:|\.\*\*|\*\*)\s*(.*)$")


def parse_fields(lines):
    """`**Key:** value` / `- **Key**: value` lines -> OrderedDict (first wins)."""
    out = OrderedDict()
    for l in lines:
        m = FIELD_RE.match(l)
        if m:
            k = strip_md(m.group(1)).strip().rstrip(":")
            if k and k not in out:
                out[k] = strip_md(m.group(2)).strip()
    return out


def prose_lines(lines):
    """Paragraph lines that are not type lines, fields, tables or captions."""
    out = []
    for l in lines:
        s = l.strip()
        if not s or s.startswith("|") or s.startswith("Table:") or s.startswith("#"):
            continue
        if re.match(r"^\*[^*].*\*$", s) and not s.startswith("**"):    # italic type line
            continue
        if FIELD_RE.match(s) and re.match(r"^\s*(?:[-•]\s*)?\*\*[^*]+:", s):
            continue
        if re.match(r"^\S{0,3}\*\*[^*]+:\*\*", s):          # field, maybe with stray chars
            continue
        out.append(s)
    return out


def lead(prose, want=180):
    """Opening prose of an entry: paragraphs joined until about `want` characters, so
    a lead-in such as "You gain the following benefits." keeps its first benefit."""
    acc = ""
    for p in prose:
        acc = (acc + " " + strip_md(p)).strip()
        if len(acc) >= want:
            break
    return acc


def parse_table(lines, start_idx):
    """Parse a markdown table whose header is lines[start_idx]. Returns
    (header, rows, row_offsets, next_idx); rows are lists of cell strings."""
    def cells(l):
        l = l.strip()
        if l.startswith("|"):
            l = l[1:]
        if l.endswith("|"):
            l = l[:-1]
        return [strip_md(c.strip()) for c in l.split("|")]
    header = cells(lines[start_idx])
    i = start_idx + 1
    if i < len(lines) and re.match(r"^\s*\|?\s*:?-{2,}", lines[i]):
        i += 1
    rows, offs = [], []
    while i < len(lines) and lines[i].strip().startswith("|"):
        rows.append(cells(lines[i]))
        offs.append(i)
        i += 1
    return header, rows, offs, i


def tables_in(doc, node):
    """All tables inside node: [{caption, header, rows:[(line_no, cells)]}]."""
    lines = doc.lines
    out, i = [], node.line
    end = node.end
    caption = None
    while i < end:
        s = lines[i].strip()                       # lines[i] is line i+1
        if s.startswith("Table:"):
            caption = s[len("Table:"):].strip()
            i += 1
            continue
        if s.startswith("|"):
            header, rows, offs, j = parse_table(lines, i)
            out.append({"caption": caption, "header": header,
                        "rows": [(o + 1, r) for o, r in zip(offs, rows)], "line": i + 1})
            caption = None
            i = j
            continue
        if s and not s.startswith("|"):
            if caption and not s.startswith("Table:"):
                pass
        i += 1
    return out


# --------------------------------------------------------------------------- #
#  extraction context
# --------------------------------------------------------------------------- #

class Extractor:
    def __init__(self, doc, pages=None):
        self.doc = doc
        self.pages = pages or {}
        self.entities = OrderedDict()
        self.failures = []
        self.warnings = []
        self.skipped = []

    # ---- page lookup (from tools/page_map.py) ----
    def page_at(self, line):
        """Page of `line`: its own location, else the nearest located line above it."""
        if not self.pages:
            return None
        import bisect
        if not hasattr(self, "_keys"):
            self._keys = sorted(int(k) for k in self.pages)
        i = bisect.bisect_right(self._keys, line) - 1
        return self.pages[str(self._keys[i])] if i >= 0 else None

    def fail(self, where, line, why, text=""):
        self.failures.append({"where": where, "line": line, "reason": why,
                              "text": text[:160]})

    def add(self, cls, label, lines, heading_path, props=None, tags=None, summary="",
            aliases=(), link="alias", key=None, quote=None, relations=None, parent=None):
        sid = "%s/%s" % (CLASS_SLUG[cls], key or slug(label))
        if sid in self.entities and cls == "ClassFeature" and (props or {}).get("level"):
            sid = "%s-level-%d" % (sid, props["level"])
        if sid in self.entities:
            n = 2
            while "%s-%d" % (sid, n) in self.entities:
                n += 1
            self.warnings.append("duplicate id %s (line %d) -> suffixed" % (sid, lines[0]))
            sid = "%s-%d" % (sid, n)
        p0 = self.page_at(lines[0])
        p1 = self.page_at(lines[1])
        rec = OrderedDict([
            ("id", sid), ("class", cls), ("label", label),
            ("aliases", sorted(set(a for a in aliases if a and a != label))),
            ("tags", [CLASS_LABEL[cls]] + [t for t in (tags or []) if t and t != CLASS_LABEL[cls]]),
            ("summary", summary), ("properties", props or {}),
            ("relations", relations or {}),
            ("heading_path", heading_path), ("lines", list(lines)),
            ("page", p0), ("page_end", p1 if p1 and p0 and p1 > p0 else None),
            ("link", link), ("quote", quote or ""),
        ])
        if parent:
            rec["parent"] = parent
        self.entities[sid] = rec
        return rec


CLASS_SLUG = OrderedDict([
    ("Spell", "spell"), ("Monster", "monster"), ("MagicItem", "magic-item"),
    ("Weapon", "weapon"), ("Armor", "armor"), ("Tool", "tool"), ("Gear", "gear"),
    ("Mount", "mount"), ("Vehicle", "vehicle"), ("Poison", "poison"),
    ("Feat", "feat"), ("Class", "class"), ("Subclass", "subclass"),
    ("ClassFeature", "class-feature"), ("Species", "species"),
    ("Background", "background"), ("Condition", "condition"), ("RuleTerm", "rule"),
    ("Language", "language"), ("Skill", "skill"), ("Ability", "ability"),
    ("DamageType", "damage-type"), ("Trap", "trap"), ("Contagion", "contagion"),
])
CLASS_LABEL = {
    "Spell": "Spell", "Monster": "Monster", "MagicItem": "Magic Item", "Weapon": "Weapon",
    "Armor": "Armor", "Tool": "Tool", "Gear": "Adventuring Gear", "Mount": "Mount",
    "Vehicle": "Vehicle", "Poison": "Poison", "Feat": "Feat", "Class": "Class",
    "Subclass": "Subclass", "ClassFeature": "Class Feature", "Species": "Species",
    "Background": "Background", "Condition": "Condition", "RuleTerm": "Rule",
    "Language": "Language", "Skill": "Skill", "Ability": "Ability",
    "DamageType": "Damage Type", "Trap": "Trap", "Contagion": "Magical Contagion",
}

# --------------------------------------------------------------------------- #
#  spells
# --------------------------------------------------------------------------- #

SPELL_TYPE_RE = re.compile(
    r"^(?:Level (\d) ([A-Z][a-z]+)|([A-Z][a-z]+) Cantrip)\s*\(([^)]*)\)\s*$")
SCHOOLS = {"Abjuration", "Conjuration", "Divination", "Enchantment", "Evocation",
           "Illusion", "Necromancy", "Transmutation"}


def extract_spells(x):
    ch = x.doc.chapter("Spells")
    desc = ch.find("Spell Descriptions")
    for group in desc.children:
        for n in group.children:
            if n.level != 4:
                x.fail("spells", n.line, "unexpected heading level %d" % n.level, n.title)
                continue
            body = x.doc.lines[n.line:n.end]
            nb = nonblank(body)
            if not nb:
                x.fail("spells", n.line, "empty spell entry", n.title)
                continue
            tline = strip_md(nb[0])
            m = SPELL_TYPE_RE.match(tline)
            if not m:
                x.fail("spells", n.line, "type line not recognised", n.title + " | " + tline)
                continue
            level = int(m.group(1)) if m.group(1) else 0
            school = m.group(2) or m.group(3)
            if school not in SCHOOLS:
                x.fail("spells", n.line, "unknown school %r" % school, n.title)
            classes = [c.strip() for c in m.group(4).split(",") if c.strip()]
            f = parse_fields(body)
            # several "**Field:** value" pairs can share a line (e.g. Forcecage)
            for fm in re.finditer(r"\*\*([A-Z][A-Za-z ]+?):\*\*\s*(.*?)(?=\s*\*\*[A-Z][A-Za-z ]+?:\*\*|$)",
                                  "\n".join(body), re.M):
                k = fm.group(1).strip()
                if k in ("Casting Time", "Range", "Components", "Component", "Duration"):
                    v = strip_md(fm.group(2)).strip()
                    if v and (k not in f or len(f[k]) > len(v)):
                        f[k] = v
            for l in body:
                if re.match(r"^\S+\*\*(Casting Time|Range|Components?|Duration):\*\*", l):
                    x.warnings.append("spell %r: stray characters before a field in the source (line %d): %r"
                                      % (n.title, n.line + body.index(l) + 1, l[:40]))
            ct = f.get("Casting Time", "")
            rng = f.get("Range", "")
            comp = f.get("Components", f.get("Component", ""))
            dur = f.get("Duration", "")
            missing = [k for k, v in (("Casting Time", ct), ("Range", rng),
                                      ("Components", comp), ("Duration", dur)) if not v]
            if missing:
                x.fail("spells", n.line, "missing field(s): %s" % ", ".join(missing), n.title)
            material = None
            mm = re.search(r"\bM \((.+)\)\s*$", comp)
            if mm:
                material = mm.group(1)
            comps = [c for c in ("V", "S", "M") if re.search(r"(^|[ ,])%s(\b|$)" % c, comp.split("(")[0])]
            ritual = bool(re.search(r"\bor Ritual\b|\bRitual\b", ct))
            conc = dur.lower().startswith("concentration")
            prose = prose_lines(body)
            first = lead(prose)
            props = OrderedDict([
                ("level", level), ("school", school), ("classes", classes),
                ("casting_time", ct), ("ritual", ritual), ("range", rng),
                ("components", comps), ("material", material), ("duration", dur),
                ("concentration", conc),
                ("higher_levels", bool(re.search(r"Using a Higher-Level Spell Slot", "\n".join(body)))),
                ("cantrip_upgrade", bool(re.search(r"Cantrip Upgrade", "\n".join(body)))),
            ])
            lvl = "Cantrip" if level == 0 else "Level %d" % level
            head = ("%s %s" % (school, "cantrip") if level == 0 else "Level %d %s spell" % (level, school.lower()))
            summ = "%s (%s). Casting time %s; range %s; components %s; duration %s. %s" % (
                head[0].upper() + head[1:], ", ".join(classes), ct, rng, comp, dur,
                first_sentences(first, 260))
            tags = [school, lvl] + (["Ritual"] if ritual else []) + (["Concentration"] if conc else [])
            x.add("Spell", n.title, (n.line, n.end), n.path(), props, tags, summ,
                  quote=first_sentences(first, 200),
                  relations={"spell_list_of": ["class/" + slug(c) for c in classes]})


# --------------------------------------------------------------------------- #
#  monsters (Monsters A–Z and Animals)
# --------------------------------------------------------------------------- #

SIZES = r"(?:Tiny|Small|Medium|Large|Huge|Gargantuan)"
MON_TYPE_RE = re.compile(r"^(%s(?: or %s)?)\s+(.+?),\s*([^,]+)$" % (SIZES, SIZES))
CR_RE = re.compile(r"^(\d+(?:/\d+)?)\s*(?:\((.*)\))?\s*$")


def _int(s):
    m = re.search(r"-?\d[\d,]*", s or "")
    return int(m.group(0).replace(",", "")) if m else None


def extract_monsters(x):
    for chap in ("Monsters A–Z", "Animals"):
        ch = x.doc.chapter(chap)
        for n in ch.children:
            body = x.doc.lines[n.line:n.end]
            nb = nonblank(body)
            tline = strip_md(nb[0]) if nb else ""
            m = MON_TYPE_RE.match(tline)
            if not m:
                x.fail("monsters", n.line, "type line not recognised", n.title + " | " + tline)
                continue
            size, ctype, align = m.group(1), m.group(2), m.group(3).strip()
            tm = re.match(r"^(.+?)\s*\((.+)\)$", ctype)
            ctype_base, ctype_tags = (tm.group(1), [t.strip() for t in tm.group(2).split(",")]) if tm else (ctype, [])
            # stat-block bullets stop at the first subsection
            stat = []
            for l in body:
                if l.startswith("### "):
                    break
                stat.append(l)
            f = parse_fields(stat)
            ac_s, hp_s = f.get("Armor Class", ""), f.get("Hit Points", "")
            cr_s = f.get("CR", "")
            crm = CR_RE.match(cr_s)
            if not (ac_s and hp_s and crm):
                x.fail("monsters", n.line, "AC/HP/CR not parsed", "%s | AC=%r HP=%r CR=%r" % (n.title, ac_s, hp_s, cr_s))
                continue
            cr = crm.group(1)
            xp_part = crm.group(2) or ""
            xp = _int(xp_part)
            lair = re.search(r"or ([\d,]+) in lair", xp_part)
            pb = re.search(r"PB \+?(\d+)", xp_part)
            hpm = re.match(r"^(\d+)\s*(?:\((.+)\))?", hp_s)
            acm = re.match(r"^(\d+)\s*(?:\((.+)\))?", ac_s)
            # ability table
            abil = OrderedDict()
            for l in stat:
                am = re.match(r"^\|\s*(STR|DEX|CON|INT|WIS|CHA)\s*\|\s*(\d+)\s*\|\s*([+\-−–]?\d+)\s*\|\s*([+\-−–]?\d+)\s*\|", l)
                if am:
                    norm = lambda v: int(v.replace("−", "-").replace("–", "-"))
                    abil[am.group(1).lower()] = {"score": int(am.group(2)), "mod": norm(am.group(3)),
                                                 "save": norm(am.group(4))}
            if len(abil) != 6:
                x.fail("monsters", n.line, "ability table has %d rows" % len(abil), n.title)
            subsections = [c.title for c in n.children]
            props = OrderedDict([
                ("size", size), ("creature_type", ctype_base), ("type_tags", ctype_tags),
                ("alignment", align),
                ("ac", int(acm.group(1)) if acm else None), ("ac_note", acm.group(2) if acm else None),
                ("hp", int(hpm.group(1)) if hpm else None), ("hit_dice", hpm.group(2) if hpm else None),
                ("speed", f.get("Speed")), ("initiative", f.get("Initiative")),
                ("abilities", abil),
                ("skills", f.get("Skills")), ("senses", f.get("Senses")),
                ("languages", f.get("Languages")), ("immunities", f.get("Immunities")),
                ("resistances", f.get("Resistances")), ("vulnerabilities", f.get("Vulnerabilities")),
                ("gear", f.get("Gear")),
                ("cr", cr), ("xp", xp), ("xp_in_lair", _int(lair.group(1)) if lair else None),
                ("proficiency_bonus", int(pb.group(1)) if pb else None),
                ("sections", subsections),
                ("chapter", chap),
            ])
            props = OrderedDict((k, v) for k, v in props.items() if v not in (None, "", [], {}))
            first_trait = ""
            for c in n.children:
                pl = prose_lines(x.doc.lines[c.line:c.end])
                if pl:
                    first_trait = strip_md(pl[0])
                    break
            summ = "%s %s%s, %s. AC %s, HP %s, CR %s%s." % (
                size, ctype_base, (" (%s)" % ", ".join(ctype_tags)) if ctype_tags else "", align,
                ac_s, hp_s, cr, (" (XP %s)" % format(xp, ",")) if xp is not None else "")
            if first_trait:
                summ += " " + first_sentences(first_trait, 200)
            tags = [ctype_base, "CR " + cr, size] + (["Animal"] if chap == "Animals" else [])
            x.add("Monster", n.title, (n.line, n.end), n.path(), props, tags, summ,
                  quote=first_sentences(first_trait, 160) if first_trait else tline)


# --------------------------------------------------------------------------- #
#  magic items
# --------------------------------------------------------------------------- #

RARITIES = ["Very Rare", "Uncommon", "Common", "Rare", "Legendary", "Artifact", "Rarity Varies"]


def split_top(s, sep=","):
    out, depth, cur = [], 0, ""
    for ch in s:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == sep and depth == 0:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    out.append(cur)
    return [o.strip() for o in out]


def extract_magic_items(x):
    az = x.doc.chapter("Magic Items").find("Magic Items A–Z")
    for n in az.walk():
        if n is az:
            continue
        if n.level != 4:
            x.fail("magic items", n.line, "unexpected heading level %d" % n.level, n.title)
            continue
        body = x.doc.lines[n.line:n.end]
        nb = nonblank(body)
        tline = strip_md(nb[0]) if nb else ""
        if not (nb and re.match(r"^\*[^*]", nb[0].strip())):
            x.fail("magic items", n.line, "no italic type line", n.title + " | " + tline)
            continue
        att = re.search(r"\(Requires Attunement(?: by ([^)]+))?\)", tline)
        core = re.sub(r"\s*\(Requires Attunement[^)]*\)", "", tline).strip()
        parts = split_top(core)
        cat_full = parts[0]
        cm = re.match(r"^([^()]+?)\s*(?:\((.+)\))?$", cat_full)
        category = cm.group(1).strip() if cm else cat_full
        subtype = cm.group(2) if cm and cm.group(2) else None
        rarity_txt = ", ".join(parts[1:]).strip()
        found = []
        rest = rarity_txt
        for r in RARITIES:
            if re.search(r"\b%s\b" % r, rest):
                found.append(r if r != "Rarity Varies" else "Varies")
                rest = re.sub(r"\b%s\b" % r, "", rest)
        if not rarity_txt or not found:
            x.fail("magic items", n.line, "rarity not recognised", n.title + " | " + tline)
            continue
        if category not in ("Armor", "Potion", "Ring", "Rod", "Scroll", "Staff", "Wand",
                            "Weapon", "Wondrous Item"):
            x.warnings.append("magic item %r: unusual category %r (line %d)" % (n.title, category, n.line))
        order = ["Common", "Uncommon", "Rare", "Very Rare", "Legendary", "Artifact", "Varies"]
        found.sort(key=order.index)
        prose = prose_lines(body)
        first = lead(prose)
        props = OrderedDict([
            ("category", category), ("category_detail", subtype), ("rarity", rarity_txt),
            ("rarities", found), ("attunement", bool(att)),
            ("attunement_by", att.group(1) if att and att.group(1) else None),
        ])
        props = OrderedDict((k, v) for k, v in props.items() if v not in (None, ""))
        summ = "%s. %s" % (tline, first_sentences(first, 280))
        tags = [category] + found + (["Requires Attunement"] if att else [])
        aliases = []
        # "Ammunition, +1, +2, or +3" -> also "+1 Ammunition"
        mplus = re.match(r"^(.+?), \+1, \+2, or \+3$", n.title)
        if mplus:
            aliases += ["+%d %s" % (i, mplus.group(1)) for i in (1, 2, 3)]
        x.add("MagicItem", n.title, (n.line, n.end), n.path(), props, tags, summ,
              aliases=aliases, quote=first_sentences(first, 160))


# --------------------------------------------------------------------------- #
#  feats, backgrounds, species
# --------------------------------------------------------------------------- #

FEAT_TYPE_RE = re.compile(r"^(Origin|General|Fighting Style|Epic Boon) Feat(?:\s*\(Prerequisite: (.+)\))?$")


def extract_feats(x):
    fd = x.doc.chapter("Feats").find("Feat Descriptions")
    for g in fd.children:
        if g.title == "Parts of a Feat":
            continue
        for n in g.children:
            body = x.doc.lines[n.line:n.end]
            nb = nonblank(body)
            tline = strip_md(nb[0]) if nb else ""
            m = FEAT_TYPE_RE.match(tline)
            if not m:
                x.fail("feats", n.line, "feat type line not recognised", n.title + " | " + tline)
                continue
            prose = prose_lines(body)
            first = lead(prose)
            rep = bool(re.search(r"\*\*_?Repeatable\.", "\n".join(body)))
            props = OrderedDict([("category", m.group(1)), ("prerequisite", m.group(2)),
                                 ("repeatable", rep)])
            props = OrderedDict((k, v) for k, v in props.items() if v is not None)
            summ = "%s%s. %s" % (tline, " Repeatable." if rep else "", first_sentences(first, 280))
            x.add("Feat", n.title, (n.line, n.end), n.path(), props,
                  [m.group(1) + " Feat"], summ, quote=first_sentences(first, 160))


def extract_backgrounds(x):
    co = x.doc.chapter("Character Origins")
    bd = co.find("Character Backgrounds", "Background Descriptions")
    for n in bd.children:
        body = x.doc.lines[n.line:n.end]
        f = parse_fields(body)
        need = ["Ability Scores", "Feat", "Skill Proficiencies", "Tool Proficiency", "Equipment"]
        miss = [k for k in need if k not in f]
        if miss:
            x.fail("backgrounds", n.line, "missing field(s): %s" % ", ".join(miss), n.title)
            continue
        feat = re.sub(r"\s*\(see \"?Feats\"?\)\s*$", "", f["Feat"]).strip()
        feat_base = re.sub(r"\s*\(.*\)$", "", feat).strip()
        props = OrderedDict([
            ("ability_scores", [a.strip() for a in f["Ability Scores"].split(",")]),
            ("feat", feat),
            ("skill_proficiencies", [s.strip() for s in re.split(r",| and ", f["Skill Proficiencies"]) if s.strip()]),
            ("tool_proficiency", re.sub(r"\s*\(see \"?Equipment\"?\)", "", f["Tool Proficiency"])),
            ("equipment", f["Equipment"]),
        ])
        summ = "Background. Ability scores: %s; feat: %s; skills: %s; tool: %s." % (
            f["Ability Scores"], feat, f["Skill Proficiencies"], props["tool_proficiency"])
        x.add("Background", n.title, (n.line, n.end), n.path(), props, [], summ,
              relations={"grants_feat": ["feat/" + slug(feat_base)],
                         "grants_skill": ["skill/" + slug(k) for k in props["skill_proficiencies"]],
                         "grants_tool": [t["id"] for t in x.entities.values() if t["class"] == "Tool"
                                         and t["label"].lower() in props["tool_proficiency"].lower()]},
              quote="Ability Scores: " + f["Ability Scores"])


def extract_species(x):
    sd = x.doc.chapter("Character Origins").find("Character Species", "Species Descriptions")
    for n in sd.children:
        body = x.doc.lines[n.line:n.end]
        f = parse_fields(body)
        if not all(k in f for k in ("Creature Type", "Size", "Speed")):
            x.fail("species", n.line, "Creature Type/Size/Speed not found", n.title)
            continue
        traits = []
        intro = None
        for l in body:
            tm = re.match(r"^\*\*_?([^*]+?)\._?\*\*", l.strip())
            if tm:
                traits.append(strip_md(tm.group(1)))
            elif intro is None and re.match(r"^As an? ", l.strip()):
                intro = l.strip()
        props = OrderedDict([("creature_type", f["Creature Type"]), ("size", f["Size"]),
                             ("speed", f["Speed"]), ("traits", traits)])
        summ = "Species. %s; size %s; speed %s. Traits: %s." % (
            f["Creature Type"], f["Size"], f["Speed"], ", ".join(traits))
        x.add("Species", n.title, (n.line, n.end), n.path(), props, [], summ,
              quote=intro or ("Creature Type: " + f["Creature Type"]))


# --------------------------------------------------------------------------- #
#  classes, subclasses, class features
# --------------------------------------------------------------------------- #

FEATURE_RE = re.compile(r"^Level (\d+): (.+)$")
SUBCLASS_RE = re.compile(r"^(\w+) Subclass: (.+)$")


def extract_classes(x):
    ch = x.doc.chapter("Classes")
    for cn in ch.children:
        cname = cn.title
        csl = slug(cname)
        # core traits: the first two-column table
        core = OrderedDict()
        for t in tables_in(x.doc, cn)[:1]:
            for _, r in t["rows"]:
                if len(r) >= 2 and r[0]:
                    core[r[0]] = r[1]
        if "Hit Point Die" not in core:
            x.fail("classes", cn.line, "core traits table not found", cname)
        props = OrderedDict([
            ("primary_ability", core.get("Primary Ability")),
            ("hit_point_die", core.get("Hit Point Die")),
            ("saving_throw_proficiencies", core.get("Saving Throw Proficiencies")),
            ("skill_proficiencies", core.get("Skill Proficiencies")),
            ("weapon_proficiencies", core.get("Weapon Proficiencies")),
            ("tool_proficiencies", core.get("Tool Proficiencies")),
            ("armor_training", core.get("Armor Training")),
            ("starting_equipment", core.get("Starting Equipment")),
        ])
        props = OrderedDict((k, v) for k, v in props.items() if v)
        intro = ""
        summ = "Class. Primary ability %s; hit point die %s; saving throws %s; armor training %s." % (
            props.get("primary_ability", "?"), props.get("hit_point_die", "?"),
            props.get("saving_throw_proficiencies", "?"), props.get("armor_training", "?"))
        saves = re.findall(r"Strength|Dexterity|Constitution|Intelligence|Wisdom|Charisma",
                           props.get("saving_throw_proficiencies", ""))
        x.add("Class", cname, (cn.line, cn.end), cn.path(), props, [], summ,
              relations={"grants_save": ["ext:%sSave" % a for a in saves]},
              quote="Primary Ability: %s" % props.get("primary_ability", ""))

        for n in cn.walk():
            if n is cn:
                continue
            sm = SUBCLASS_RE.match(n.title)
            if sm:
                if sm.group(1) != cname:
                    x.warnings.append("subclass heading %r inside class %s" % (n.title, cname))
                body = x.doc.lines[n.line:(n.children[0].line - 1 if n.children else n.end)]
                prose = prose_lines(body)
                first = lead(prose)
                feats = [FEATURE_RE.match(c.title).group(2) for c in n.children if FEATURE_RE.match(c.title)]
                x.add("Subclass", sm.group(2), (n.line, n.end), n.path(),
                      OrderedDict([("class", cname), ("features", feats)]), [cname + " Subclass"],
                      "%s subclass. %s" % (cname, first_sentences(first, 280)),
                      key=slug(sm.group(2)), quote=first_sentences(first, 160),
                      relations={"subclass_of": ["class/" + csl]})
                continue
            fm = FEATURE_RE.match(n.title)
            if fm:
                lvl, fname = int(fm.group(1)), fm.group(2)
                sub = None
                p = n.parent
                while p is not None and p is not cn:
                    s2 = SUBCLASS_RE.match(p.title)
                    if s2:
                        sub = s2.group(2)
                    p = p.parent
                if re.match(r"^%s Subclass$" % re.escape(cname), fname):
                    x.skipped.append({"line": n.line, "heading": n.title,
                                      "why": "subclass-choice placeholder, not a feature"})
                    continue
                body = x.doc.lines[n.line:n.end]
                prose = prose_lines(body)
                first = lead(prose)
                owner = ("subclass/" + slug(sub)) if sub else ("class/" + csl)
                key = "%s-%s%s" % (csl, (slug(sub) + "-") if sub else "", slug(fname))
                props = OrderedDict([("class", cname), ("level", lvl)])
                if sub:
                    props["subclass"] = sub
                summ = "%s feature (level %d%s). %s" % (cname, lvl, (", " + sub) if sub else "",
                                                        first_sentences(first, 280))
                x.add("ClassFeature", fname, (n.line, n.end), n.path(), props,
                      [cname + " Feature"] + ([sub] if sub else []), summ, key=key,
                      link="definition", quote=first_sentences(first, 160),
                      relations={"feature_of": [owner]})
                continue
            if n.title in ("Metamagic Options", "Eldritch Invocation Options"):
                kind = "Metamagic Option" if n.title.startswith("Metamagic") else "Eldritch Invocation"
                for o in n.children:
                    body = x.doc.lines[o.line:o.end]
                    nb = nonblank(body)
                    tl = strip_md(nb[0]) if nb and re.match(r"^\*[^*]", nb[0].strip()) else ""
                    prose = prose_lines(body)
                    first = lead(prose)
                    props = OrderedDict([("class", cname), ("option_of", kind)])
                    cm = re.match(r"^Cost: (.+)$", tl)
                    pm = re.match(r"^Prerequisite: (.+)$", tl)
                    if cm:
                        props["cost"] = cm.group(1)
                    if pm:
                        props["prerequisite"] = pm.group(1)
                    if tl and not (cm or pm):
                        x.fail("classes", o.line, "option type line not recognised", o.title + " | " + tl)
                    summ = "%s (%s)%s. %s" % (kind, cname, ("; " + tl) if tl else "",
                                              first_sentences(first, 260))
                    x.add("ClassFeature", o.title, (o.line, o.end), o.path(), props, [kind], summ,
                          key="%s-%s" % (csl, slug(o.title)), quote=first_sentences(first, 160),
                          relations={"feature_of": ["class/" + csl]})


# --------------------------------------------------------------------------- #
#  rules glossary, abilities, skills, damage types, languages
# --------------------------------------------------------------------------- #

def extract_glossary(x):
    rd = x.doc.chapter("Rules Glossary").find("Rules Definitions")
    for n in rd.children:
        m = re.match(r"^(.+?)\s*\[([^\]]+)\]$", n.title)
        label, tag = (m.group(1), m.group(2)) if m else (n.title, None)
        body = x.doc.lines[n.line:n.end]
        prose = prose_lines(body)
        first = lead(prose)
        see = re.findall(r'"([^"]+)"', " ".join(strip_md(p) for p in prose if "See also" in strip_md(p)))
        if not first:                      # an entry that is only a table
            rows = [strip_md(l).strip("| ") for l in body if l.strip().startswith("|")
                    and not re.match(r"^\s*\|[\s:|-]+\|\s*$", l)]
            first = first_sentences("; ".join(re.sub(r"\s*\|\s*", ": ", r, count=1) for r in rows[1:]), 300)
        cls = "Condition" if tag == "Condition" else "RuleTerm"
        props = OrderedDict([("glossary_tag", tag)]) if tag else OrderedDict()
        if see:
            props["see_also"] = see
        summ = ("%s%s" % (("[%s] " % tag) if tag and cls != "Condition" else "", first_sentences(first, 320)))
        x.add(cls, label, (n.line, n.end), n.path(), props, [tag] if tag else ["Glossary"],
              summ, quote=first_sentences(first, 160), aliases=[n.title] if tag else [])


def _table_by_caption(x, node, caption):
    for t in tables_in(x.doc, node):
        if t["caption"] and t["caption"].strip().startswith(caption):
            return t
    return None


def extract_small_tables(x):
    pg = x.doc.chapter("Playing the Game")
    t = _table_by_caption(x, pg, "Ability Descriptions")
    if not t:
        x.fail("abilities", pg.line, "Ability Descriptions table not found")
    else:
        for ln, r in t["rows"]:
            x.add("Ability", r[0], (ln, ln), pg.find("The Six Abilities").path(),
                  OrderedDict([("measures", r[1])]), [], "Ability score. Measures: %s." % r[1],
                  quote="%s | %s" % (r[0], r[1]))
    t = _table_by_caption(x, pg, "Skills")
    if not t:
        x.fail("skills", pg.line, "Skills table not found")
    else:
        for ln, r in t["rows"]:
            x.add("Skill", r[0], (ln, ln), ["Playing the Game", "Proficiency", "Skill Proficiencies"],
                  OrderedDict([("ability", r[1]), ("example_uses", r[2])]), [r[1] + " Skill"],
                  "Skill (%s). %s" % (r[1], r[2]), quote=r[2],
                  relations={"governing_ability": ["ability/" + slug(r[1])]})
    rg = x.doc.chapter("Rules Glossary")
    t = _table_by_caption(x, rg, "Damage Types")
    if not t:
        x.fail("damage types", rg.line, "Damage Types table not found")
    else:
        for ln, r in t["rows"]:
            x.add("DamageType", r[0], (ln, ln), ["Rules Glossary", "Rules Definitions", "Damage Types"],
                  OrderedDict([("examples", r[1])]), [], "Damage type. Examples: %s." % r[1],
                  aliases=["%s damage" % r[0]], link="alias-only", quote="%s | %s" % (r[0], r[1]))
    cc = x.doc.chapter("Character Creation")
    for cap, rare in (("Standard Languages", False), ("Rare Languages", True)):
        t = _table_by_caption(x, cc, cap)
        if not t:
            x.fail("languages", cc.line, "%s table not found" % cap)
            continue
        for ln, r in t["rows"]:
            cells = [r[-1]] if not rare else r
            for c in cells:
                c = c.strip()
                if not c:
                    continue
                dial = c.endswith("*")
                name = c.rstrip("*").strip()
                props = OrderedDict([("rarity", "Rare" if rare else "Standard")])
                if not rare and r[0] not in ("—", "-"):
                    props["roll_1d12"] = r[0]
                summ = "%s language." % ("Rare" if rare else "Standard")
                if dial:
                    props["dialects"] = ["Aquan", "Auran", "Ignan", "Terran"]
                    summ += " Includes the Aquan, Auran, Ignan, and Terran dialects."
                x.add("Language", name, (ln, ln), ["Character Creation", "Create Your Character",
                                                   "Step 2: Character Origin"],
                      props, [props["rarity"] + " Language"], summ, link="definition",
                      quote=c)


# --------------------------------------------------------------------------- #
#  equipment
# --------------------------------------------------------------------------- #

def swap_comma(name):
    """'Clothes, Fine' -> 'Fine Clothes'; 'Saddle - Exotic' -> 'Exotic Saddle'."""
    m = re.match(r"^([^,]+), (.+)$", name) or re.match(r"^(.+?) - (.+)$", name)
    if m:
        return "%s %s" % (m.group(2), m.group(1))
    return None


COST_HEAD_RE = re.compile(r"^(.+?)\s*\(([^()]*(?:GP|SP|CP|PP|EP|Varies)[^()]*)\)$")


def extract_equipment(x):
    eq = x.doc.chapter("Equipment")
    # weapons
    wt = eq.find("Weapons", "Weapon Tables")
    for t in tables_in(x.doc, wt):
        cap = (t["caption"] or "").strip()
        m = re.match(r"^(Simple|Martial) (Melee|Ranged) Weapons", cap)
        if not m:
            x.fail("weapons", t["line"], "weapon table caption not recognised", cap)
            continue
        for ln, r in t["rows"]:
            if len(r) < 6:
                x.fail("weapons", ln, "weapon row has %d cells" % len(r), " | ".join(r))
                continue
            name, dmg, prop, mastery, weight, cost = r[:6]
            dm = re.match(r"^(\d+(?:d\d+)?)\s+(\w+)$", dmg)
            props = OrderedDict([
                ("category", m.group(1)), ("kind", m.group(2)),
                ("damage", dm.group(1) if dm else dmg), ("damage_type", dm.group(2) if dm else None),
                ("properties", [] if prop in ("—", "-", "") else split_top(prop)),
                ("mastery", mastery), ("weight", weight), ("cost", cost),
            ])
            if not dm:
                x.fail("weapons", ln, "damage not parsed", dmg)
            summ = "%s %s weapon. Damage %s; properties: %s; mastery: %s; weight %s; cost %s." % (
                m.group(1), m.group(2).lower(), dmg, prop, mastery, weight, cost)
            rel = {}
            if dm:
                rel["damage_type"] = ["damage-type/" + slug(dm.group(2))]
            rm = re.search(r"Range (\d+)/(\d+)", prop)
            if rm:
                props["normal_range"], props["long_range"] = rm.group(1) + " ft.", rm.group(2) + " ft."
            x.add("Weapon", name, (ln, ln), wt.path(), props,
                  ["%s Weapon" % m.group(1), "%s Weapon" % m.group(2)], summ,
                  quote="| %s |" % " | ".join(r), relations=rel)
    # armor
    ar = eq.find("Armor")
    for t in tables_in(x.doc, ar):
        cap = (t["caption"] or "").strip()
        m = re.match(r"^(Light Armor|Medium Armor|Heavy Armor|Shield)\s*\((.+)\)", cap)
        if not m:
            x.fail("armor", t["line"], "armor table caption not recognised", cap)
            continue
        for ln, r in t["rows"]:
            name, ac, stren, stealth, weight, cost = (r + [""] * 6)[:6]
            props = OrderedDict([("category", m.group(1)), ("armor_class", ac),
                                 ("strength", None if stren in ("—", "") else stren),
                                 ("stealth", None if stealth in ("—", "") else stealth),
                                 ("weight", weight), ("cost", cost), ("don_doff", m.group(2))])
            props = OrderedDict((k, v) for k, v in props.items() if v)
            summ = "%s. AC %s%s%s; weight %s; cost %s; %s." % (
                m.group(1), ac, ("; requires " + stren) if props.get("strength") else "",
                ("; Stealth " + stealth) if props.get("stealth") else "", weight, cost, m.group(2))
            x.add("Armor", name, (ln, ln), ar.path(), props, [m.group(1)], summ,
                  quote="| %s |" % " | ".join(r))
    # weapon properties and masteries -> rules
    for sec, tag in (("Properties", "Weapon Property"), ("Mastery Properties", "Weapon Mastery Property")):
        node = eq.find("Weapons", sec)
        for n in node.children:
            body = x.doc.lines[n.line:n.end]
            prose = prose_lines(body)
            first = lead(prose)
            x.add("RuleTerm", n.title, (n.line, n.end), n.path(),
                  OrderedDict([("rule_kind", tag)]), [tag],
                  "%s. %s" % (tag, first_sentences(first, 300)),
                  key=slug(n.title) + ("-property" if tag == "Weapon Property" else "-mastery"),
                  aliases=["%s (%s)" % (n.title, tag)], link="definition",
                  quote=first_sentences(first, 160))
    # tools
    tools = eq.find("Tools")
    for grp in ("Artisan's Tools", "Other Tools"):
        g = tools.find(grp)
        if not g:
            x.fail("tools", tools.line, "group %r not found" % grp)
            continue
        for n in g.children:
            m = COST_HEAD_RE.match(n.title)
            if not m:
                x.fail("tools", n.line, "tool heading without cost", n.title)
                continue
            body = x.doc.lines[n.line:n.end]
            f = parse_fields(body)
            props = OrderedDict([("tool_group", grp), ("cost", m.group(2))])
            for k in ("Ability", "Weight", "Utilize", "Craft", "Variants"):
                if k in f:
                    props[k.lower()] = f[k]
            prose = prose_lines(body)
            first = lead(prose)
            summ = "%s (%s). Ability %s; utilize: %s; craft: %s." % (
                "Artisan's tools" if grp == "Artisan's Tools" else "Tool", m.group(2),
                props.get("ability", "—"), props.get("utilize", "—"), props.get("craft", "—"))
            if first:
                summ += " " + first_sentences(first, 160)
            x.add("Tool", m.group(1), (n.line, n.end), n.path(), props, [grp], summ,
                  quote="Ability: %s" % props.get("ability", ""))
    # adventuring gear: table rows + described entries, merged by name
    ag = eq.find("Adventuring Gear")
    t = _table_by_caption(x, ag, "Adventuring Gear")
    rows = OrderedDict()
    if t:
        for ln, r in t["rows"]:
            rows[r[0]] = (ln, r)
    else:
        x.fail("gear", ag.line, "Adventuring Gear table not found")
    described = OrderedDict()
    for n in ag.children:
        m = COST_HEAD_RE.match(n.title)
        if not m:
            x.fail("gear", n.line, "gear heading without cost", n.title)
            continue
        described[m.group(1)] = (n, m.group(2))
    variants = {}
    for name in list(rows):
        vm = re.match(r"^(.+?) \((.+)\)$", name)
        if vm and vm.group(1) in described:
            variants.setdefault(vm.group(1), []).append(
                {"variant": vm.group(2), "weight": rows[name][1][1], "cost": rows[name][1][2]})
            rows.pop(name)
    names = list(rows) + [k for k in described if k not in rows]
    for name in names:
        ln_r = rows.get(name)
        dn = described.get(name)
        props = OrderedDict()
        if ln_r:
            props["weight"] = ln_r[1][1]
            props["cost"] = ln_r[1][2]
        if name in variants:
            props["variants"] = variants[name]
        if dn:
            props["cost"] = dn[1]
            n = dn[0]
            lines = (n.line, n.end)
            path = n.path()
            prose = prose_lines(x.doc.lines[n.line:n.end])
            first = lead(prose)
        else:
            lines = (ln_r[0], ln_r[0])
            path = ag.path()
            first = ""
            x.warnings.append("gear %r only in the table (no description)" % name)
        summ = "Adventuring gear. Cost %s%s.%s" % (props.get("cost", "?"),
                                                  ("; weight " + props["weight"].rstrip(".")) if props.get("weight") else "",
                                                  (" " + first_sentences(first, 260)) if first else "")
        al = [swap_comma(name)] if swap_comma(name) else []
        x.add("Gear", name, lines, path, props, [], summ, aliases=al,
              quote=first_sentences(first, 160) if first else name,
              relations={"table_row": [ln_r[0]]} if ln_r and dn else None)
    # mounts, tack, vehicles
    mv = eq.find("Mounts and Vehicles")
    for t in tables_in(x.doc, mv):
        cap = (t["caption"] or "").strip()
        for ln, r in t["rows"]:
            name = r[0]
            alias = swap_comma(name)
            if cap.startswith("Mounts and Other Animals"):
                props = OrderedDict([("carrying_capacity", r[1]), ("cost", r[2])])
                stat = alias or name
                x.add("Mount", name, (ln, ln), mv.path(), props, [],
                      "Mount. Carrying capacity %s; cost %s." % (r[1], r[2]),
                      aliases=[alias] if alias else [], link="definition",
                      relations={"stat_block": ["monster/" + slug(stat)]}, quote="| %s |" % " | ".join(r))
            elif cap.startswith("Tack, Harness"):
                drawn = name in ("Carriage", "Cart", "Chariot", "Sled", "Wagon")
                if drawn:
                    x.add("Vehicle", name, (ln, ln), mv.path(),
                          OrderedDict([("vehicle_kind", "Drawn"), ("weight", r[1]), ("cost", r[2])]),
                          ["Drawn Vehicle"], "Drawn vehicle. Weight %s; cost %s." % (r[1], r[2]),
                          quote="| %s |" % " | ".join(r))
                elif name.startswith("Saddle"):
                    x.add("Gear", alias or name, (ln, ln), mv.path(),
                          OrderedDict([("weight", r[1]), ("cost", r[2]), ("gear_group", "Tack and Harness")]),
                          ["Tack and Harness"], "Tack and harness. Weight %s; cost %s." % (r[1], r[2]),
                          aliases=[name], quote="| %s |" % " | ".join(r))
                else:
                    x.skipped.append({"line": ln, "heading": name, "why": "service/upkeep row, not an item"})
            elif cap.startswith("Airborne and Waterborne"):
                h = t["header"]
                props = OrderedDict([("vehicle_kind", "Airborne" if name == "Airship" else "Waterborne")])
                for k, v in zip(h[1:], r[1:]):
                    props[slug(k).replace("-", "_")] = v
                x.add("Vehicle", name, (ln, ln), mv.path(), props, [props["vehicle_kind"] + " Vehicle"],
                      "%s vehicle. %s." % (props["vehicle_kind"],
                                           "; ".join("%s %s" % (k, v) for k, v in zip(h[1:], r[1:]))),
                      quote="| %s |" % " | ".join(r))
            else:
                x.fail("mounts/vehicles", t["line"], "table caption not recognised", cap)


# --------------------------------------------------------------------------- #
#  gameplay toolbox: poisons, traps, contagions
# --------------------------------------------------------------------------- #

def extract_toolbox(x):
    tb = x.doc.chapter("Gameplay Toolbox")
    sp = tb.find("Poison", "Sample Poisons")
    for n in sp.children:
        m = COST_HEAD_RE.match(n.title)
        if not m:
            x.fail("poisons", n.line, "poison heading without cost", n.title)
            continue
        body = x.doc.lines[n.line:n.end]
        nb = nonblank(body)
        tl = strip_md(nb[0]) if nb and re.match(r"^\*[^*]", nb[0].strip()) else ""
        prose = prose_lines(body)
        first = lead(prose)
        props = OrderedDict([("cost", m.group(2))])
        if tl:
            props["poison_type"] = tl
        x.add("Poison", m.group(1), (n.line, n.end), n.path(), props, [tl] if tl else [],
              "Poison%s, %s per dose. %s" % ((" (%s)" % tl) if tl else "", m.group(2),
                                             first_sentences(first, 260)),
              quote=first_sentences(first, 160))
    et = tb.find("Traps", "Example Traps")
    for n in et.children:
        body = x.doc.lines[n.line:n.end]
        nb = nonblank(body)
        tl = strip_md(nb[0]) if nb and re.match(r"^\*[^*]", nb[0].strip()) else ""
        f = parse_fields(body)
        prose = prose_lines(body)
        first = lead(prose)
        props = OrderedDict([("trap_type", tl or None)])
        for k in ("Trigger", "Duration"):
            if k in f:
                props[k.lower()] = f[k]
        props = OrderedDict((k, v) for k, v in props.items() if v)
        if not tl:
            x.warnings.append("trap %r has no italic type line (line %d)" % (n.title, n.line))
        x.add("Trap", n.title, (n.line, n.end), n.path(), props, [], "Trap%s. %s" % (
            (" (%s)" % tl) if tl else "", first_sentences(first, 280)), quote=first_sentences(first, 160))
    ec = tb.find("Curses and Magical Contagions", "Magical Contagions", "Example Contagions")
    con = ec.parent if ec else None
    if not con:
        x.fail("contagions", tb.line, "Magical Contagions section not found")
    else:
        for n in con.children:
            if n.title in ("Rest and Recuperation", "Example Contagions"):
                continue
            body = x.doc.lines[n.line:n.end]
            prose = prose_lines(body)
            first = lead(prose)
            x.add("Contagion", n.title, (n.line, n.end), n.path(), OrderedDict(), [],
                  "Magical contagion. %s" % first_sentences(first, 300), quote=first_sentences(first, 160))


# --------------------------------------------------------------------------- #
#  main
# --------------------------------------------------------------------------- #

def check_concat(corpus):
    fs = sorted("./" + os.path.relpath(p, corpus).replace(os.sep, "/")
                for p in glob.glob(os.path.join(corpus, "src", "**", "*.md"), recursive=True))
    parts = [open(os.path.join(corpus, f), encoding="utf-8").read() for f in fs]
    single = open(os.path.join(corpus, MD_NAME), encoding="utf-8").read()
    return "\n".join(parts) == single, [f[2:] for f in fs]


def disambiguate(entities):
    """Labels shared by entities of different classes get a qualified alias
    ("Shield (Spell)"), so a consumer can resolve either one by name."""
    by_label = {}
    for e in entities.values():
        by_label.setdefault(e["label"].lower(), []).append(e)
    clashes = []
    for lab, es in by_label.items():
        if len(es) > 1:
            for e in es:
                qual = CLASS_LABEL[e["class"]]
                if e["class"] == "ClassFeature":
                    qual = e["properties"].get("class", qual)
                    if e["properties"].get("subclass"):
                        qual += ", " + e["properties"]["subclass"]
                al = "%s (%s)" % (e["label"], qual)
                if al not in e["aliases"] and al != e["label"]:
                    e["aliases"] = sorted(set(e["aliases"]) | {al})
            clashes.append({"label": es[0]["label"], "ids": [e["id"] for e in es]})
    return clashes


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--corpus", default=os.path.join(ROOT, "..", "dndsrd5.2_markdown"))
    ap.add_argument("--pages", default=os.path.join(ROOT, "ontology", "_extract", "pages.json"))
    ap.add_argument("--out", default=os.path.join(ROOT, "ontology", "_extract"))
    args = ap.parse_args()

    corpus = os.path.abspath(args.corpus)
    same, files = check_concat(corpus)
    if not same:
        raise SystemExit("%s is not the concatenation of src/**/*.md — rebuild it upstream first" % MD_NAME)
    md_path = os.path.join(corpus, MD_NAME)
    doc = srdmd.load(md_path)

    pages = {}
    if os.path.exists(args.pages):
        pj = json.load(open(args.pages, encoding="utf-8"))
        pages = pj.get("lines", {})
    x = Extractor(doc, pages)

    for fn in (extract_glossary, extract_small_tables, extract_equipment, extract_classes,
               extract_backgrounds, extract_species, extract_feats, extract_spells,
               extract_magic_items, extract_monsters, extract_toolbox):
        fn(x)

    clashes = disambiguate(x.entities)

    # type lines that tools/verify_pdf.py found to differ from the official PDF
    pdf_diffs = []
    pc = os.path.join(args.out, "pdf_check.json")
    if os.path.exists(pc):
        for d in json.load(open(pc, encoding="utf-8"))["differences"]:
            e = x.entities.get(d["id"])
            if e:
                e["properties"]["type_line_differs_from_pdf"] = True
                pdf_diffs.append(d)

    # dangling relations
    for e in x.entities.values():
        for rel, tgts in list(e["relations"].items()):
            if rel == "table_row":
                continue
            ok = [t for t in tgts if t in x.entities or t.startswith("ext:")]
            bad = [t for t in tgts if t not in ok]
            for b in bad:
                x.warnings.append("%s: %s -> %s does not resolve (dropped)" % (e["id"], rel, b))
            e["relations"][rel] = ok
        e["relations"] = {k: v for k, v in e["relations"].items() if v}

    counts = Counter(e["class"] for e in x.entities.values())
    sha = hashlib.sha256(open(md_path, "rb").read()).hexdigest()
    os.makedirs(args.out, exist_ok=True)
    with open(os.path.join(args.out, "entities.json"), "w", encoding="utf-8") as f:
        json.dump({"source": {"file": MD_NAME, "sha256": sha, "lines": len(doc.lines)},
                   "entities": list(x.entities.values())}, f, ensure_ascii=False, indent=1)
    report = OrderedDict([
        ("source", {"file": MD_NAME, "sha256": sha, "src_files": files,
                    "concatenation_verified": True}),
        ("pages", {"located_lines": len(pages), "available": bool(pages),
                   "entities_with_page": sum(1 for e in x.entities.values() if e["page"])}),
        ("counts", OrderedDict(sorted(counts.items()))),
        ("total", len(x.entities)),
        ("heading_fixups", doc.fixups_applied),
        ("parse_failures", x.failures),
        ("markdown_differs_from_pdf", pdf_diffs),
        ("skipped_by_rule", x.skipped),
        ("label_clashes", clashes),
        ("warnings", x.warnings),
    ])
    with open(os.path.join(args.out, "report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    print("extracted %d entities:" % len(x.entities))
    for k, v in sorted(counts.items(), key=lambda kv: -kv[1]):
        print("  %-14s %4d" % (k, v))
    print("parse failures: %d, skipped by rule: %d, label clashes: %d, warnings: %d"
          % (len(x.failures), len(x.skipped), len(clashes), len(x.warnings)))
    for fl in x.failures:
        print("  FAIL [%s] L%d %s: %s" % (fl["where"], fl["line"], fl["reason"], fl["text"]))


if __name__ == "__main__":
    main()
