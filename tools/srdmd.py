#!/usr/bin/env python3
"""
srdmd.py — parse the SRD 5.2 markdown (openfantasymap/dndsrd5.2_markdown) into a
heading tree, with a small, explicit table of heading-level fixups.

The markdown is one file, `DND-SRD-5.2-CC.md`, the concatenation of `src/**/*.md`
(checked by tools/extract_srd.py). Every node of the tree records the 1-based line
range it covers in that file, so every extracted entity and chunk can point back to
exact source lines (an RFC 5147 `line=` fragment) as well as to its heading path.

Fixups: the conversion from PDF left a few headings at the wrong level (a background
at H2, a spell at H3, class features at H3, bold markers inside headings). They are
corrected here, by exact heading text and chapter, so the tree matches the structure
of the printed document. Nothing is guessed: a heading that is not in the table keeps
the level the markdown gives it.
"""
import re

HEAD_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*$")

# (chapter H1, heading text after cleaning, level in the markdown) -> corrected level.
# The chapter is the H1 the heading sits under. Use None as chapter to match anywhere.
LEVEL_FIXUPS = {
    ("Character Origins", "Soldier", 2): 4,               # a background, printed with the others
    ("Spells", "Freezing Sphere", 3): 4,                  # a spell description
    ("Classes", "Level 3: Primal Knowledge", 3): 4,       # Barbarian feature
    ("Classes", "Level 19: Epic Boon", 3): 4,             # Fighter feature
    ("Classes", "Level 17: Thief's Reflexes", 3): 4,      # Rogue (Thief) feature
    ("Classes", "As a Multiclass Character", 2): 4,       # Paladin, "Becoming a Paladin"
}


def clean_inline(s):
    """Strip markdown emphasis/links from a heading or a short field."""
    s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s)
    s = s.replace("**", "").replace("__", "")
    s = re.sub(r"(?<![\w*])\*(?!\s)([^*]+?)\*(?![\w*])", r"\1", s)   # *italic*
    s = re.sub(r"(?<![\w_])_(?!\s)([^_]+?)_(?![\w_])", r"\1", s)
    s = s.replace("’", "'").replace("‘", "'")
    s = s.replace(" ", " ")
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"\s*…$", "", s)                                     # "Becoming a Bard …"
    return s.strip(' "')


class Node:
    __slots__ = ("title", "raw_title", "level", "line", "end", "parent", "children", "chapter")

    def __init__(self, title, raw_title, level, line, parent, chapter):
        self.title = title
        self.raw_title = raw_title
        self.level = level
        self.line = line          # 1-based line of the heading
        self.end = None           # 1-based last line covered (inclusive)
        self.parent = parent
        self.children = []
        self.chapter = chapter

    def path(self):
        out, n = [], self
        while n is not None and n.level > 0:
            out.append(n.title)
            n = n.parent
        return out[::-1]

    def walk(self):
        yield self
        for c in self.children:
            yield from c.walk()

    def find(self, *titles):
        """Descend by exact child titles."""
        n = self
        for t in titles:
            nxt = [c for c in n.children if c.title == t]
            if not nxt:
                return None
            n = nxt[0]
        return n

    def __repr__(self):
        return "Node(%r, h%d, L%d-%s)" % (self.title, self.level, self.line, self.end)


class Doc:
    def __init__(self, text):
        self.lines = text.split("\n")          # lines[i] is line i+1
        self.root = Node("", "", 0, 0, None, None)
        self.fixups_applied = []
        self._parse()

    def _parse(self):
        stack = [self.root]
        chapter = None
        in_fence = False
        for i, raw in enumerate(self.lines, start=1):
            if raw.startswith("```"):
                in_fence = not in_fence
            if in_fence:
                continue
            m = HEAD_RE.match(raw)
            if not m:
                continue
            level = len(m.group(1))
            title = clean_inline(m.group(2))
            if not title:
                continue
            if level == 1:
                chapter = title
            fix = LEVEL_FIXUPS.get((chapter, title, level)) or LEVEL_FIXUPS.get((None, title, level))
            if fix:
                self.fixups_applied.append({"line": i, "heading": title, "from": level, "to": fix})
                level = fix
            while stack[-1].level >= level:
                done = stack.pop()
                done.end = i - 1
            node = Node(title, m.group(2), level, i, stack[-1], chapter)
            stack[-1].children.append(node)
            stack.append(node)
        last = len(self.lines)
        while stack:
            stack.pop().end = last
        self.root.end = last

    def chapter(self, title):
        for c in self.root.children:
            if c.title == title:
                return c
        return None

    def text(self, start, end):
        """Raw lines start..end inclusive (1-based)."""
        return "\n".join(self.lines[start - 1:end])

    def body(self, node, include_children=True):
        """(first_line, last_line, raw text) of a node's body, below its heading."""
        start = node.line + 1
        end = node.end if include_children else (
            node.children[0].line - 1 if node.children else node.end)
        return start, end, self.text(start, end)


def load(path):
    with open(path, encoding="utf-8") as f:
        return Doc(f.read())
