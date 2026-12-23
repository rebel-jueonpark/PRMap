"""Compares two versions of a structure and says what changed, in plain data.

The result only depends on the code: running it twice gives the same answer.
"""
from __future__ import annotations

import posixpath
import re
from collections import Counter, defaultdict

from .extract import Structure
from .facts import is_test

SCHEMA = "codemap.diff/1"
WORD = re.compile(r"\w+|[^\w\s]")
MODIFIERS = frozenset("public protected private abstract static final sealed default synchronized native strictfp inline virtual constexpr extern export async override readonly".split())


# -- which old thing is which new thing ----------------------------------------------------------
def match_nodes(base: Structure, head: Structure, renames: dict[str, str]) -> dict[str, str]:
    """Maps node ids of the base to node ids of the head, following renames and moves."""
    match: dict[str, str] = {}
    head_files = set(head.files)
    for path in base.files:
        new = path if path in head_files and path not in renames else renames.get(path)
        if new in head_files:
            match[path] = new
    taken = set(match.values())
    children = defaultdict(list)
    for node in base.nodes.values():
        if node["kind"] != "file":
            children[node["parent"]].append(node)

    def pair(old_parent, new_parent):
        for node in children[old_parent]:
            target = _child_id(new_parent, node["name"])
            new = head.nodes.get(target)
            if new and target not in taken and (new["kind"] == "class") == (node["kind"] == "class"):
                match[node["id"]] = target
                taken.add(target)
                pair(node["id"], target)

    for old, new in list(match.items()):
        pair(old, new)

    # What is left over on both sides may have moved. Classes first: their methods follow them.
    words: dict = {}
    for kinds in (("class",), ("function", "method")):
        gone = [n for n in base.nodes.values() if n["kind"] in kinds and n["id"] not in match]
        come = [n for n in head.nodes.values() if n["kind"] in kinds and n["id"] not in taken]
        by_name, by_body = defaultdict(list), defaultdict(list)
        for n in come:
            by_name[n["name"]].append(n)
            by_body[n["_body"]].append(n)
        names_gone = Counter(n["name"] for n in gone)
        few = len(gone) * len(come) <= 40_000
        ranked = []
        for old in gone:
            size = _size(base, old)
            home = match.get(old["parent"])
            seen = set()

            def offer(new, rank, score):
                seen.add(new["id"])
                ranked.append((rank, -score, -_near(old["path"], new["path"]), old["id"], new["id"]))

            for new in by_name[old["name"]]:
                score, small = _alike(base, old, head, new, words), min(size, _size(head, new))
                if small == 0:                                       # no code at all, as in an interface
                    need = 1.0 if len(by_name[old["name"]]) == names_gone[old["name"]] == 1 and _signatures(old) == _signatures(new) else 2
                elif small < 12:
                    need = 0.9                                       # tiny bodies look alike by chance
                elif len(by_name[old["name"]]) == names_gone[old["name"]] == 1:
                    need = 0.3
                else:
                    need = 0.45
                if score >= need:
                    offer(new, 0, score)
            if size >= 15 and old["kind"] != "class":
                for new in by_body[old["_body"]]:
                    if new["id"] not in seen:
                        offer(new, 1, 1.0)
            if size >= 6 and few:
                for new in come:
                    small = min(size, _size(head, new))
                    if new["id"] in seen or small < (6 if new["parent"] == home else 15):
                        continue
                    need = 0.75 if new["parent"] == home else 0.85 if old["kind"] != "class" else 0.6 if small >= 60 else 0.8
                    if _may_reach(base, old, head, new, words, need):
                        score = _alike(base, old, head, new, words)
                        if score >= need:
                            offer(new, 2, score)
        for *_, old_id, new_id in sorted(ranked):
            if old_id not in match and new_id not in taken:
                match[old_id] = new_id
                taken.add(new_id)
                pair(old_id, new_id)
    return match


def _child_id(parent, name):
    return f"{parent}.{name}" if "::" in parent else f"{parent}::{name}"


def _size(s, node):
    """Words in the definition; a class counts its methods."""
    if node["kind"] != "class":
        return sum(s.facts[p].defs[i].size for p, i in node["_def"])
    prefix = node["id"] + "."
    return sum(
        d.size for p in {p for p, _ in node["_def"]} for id_, d in zip(s.linker.ids[p], s.facts[p].defs) if id_ == node["id"] or id_.startswith(prefix)
    )


def _code(s, node):
    out = []
    for p, i in node["_def"]:
        out.append(s.facts[p].defs[i].code)
        if node["kind"] == "class":
            prefix = node["id"] + "."
            out.extend(d.code for id_, d in zip(s.linker.ids[p], s.facts[p].defs) if id_.startswith(prefix))
    return " ".join(out)


def _words(s, node, side, words):
    key = (side, node["id"])
    if key not in words:
        count = Counter(WORD.findall(_code(s, node)))
        words[key] = (count, sum(count.values()))
    return words[key]


def _alike(a, x, b, y, words):
    """How much of the code of two definitions is the same, from 0 to 1."""
    if x["_body"] == y["_body"] and x["kind"] != "class":
        return 1.0
    (p, n), (q, m) = _words(a, x, "a", words), _words(b, y, "b", words)
    return 2 * sum((p & q).values()) / (n + m) if n + m else 1.0


def _may_reach(a, x, b, y, words, need):
    """Whether the lengths alone still allow this much likeness."""
    n, m = _words(a, x, "a", words)[1], _words(b, y, "b", words)[1]
    return n + m > 0 and 2 * min(n, m) / (n + m) >= need


def _near(a, b):
    n = 0
    for x, y in zip(a.split("/"), b.split("/")):
        if x != y:
            break
        n += 1
    return n


# -- the comparison ------------------------------------------------------------------------------
class Comparison:
    def __init__(self, base: Structure, head: Structure, renames: dict[str, str] | None = None, edited: set[str] | None = None):
        """`edited` names the head files whose content differs from the base."""
        self.base, self.head = base, head
        self.match = match_nodes(base, head, renames or {})
        self.back = {new: old for old, new in self.match.items()}
        if edited is None:
            edited = {n for o, n in self.match.items() if head.nodes[n]["kind"] == "file" and base.nodes[o]["_body"] != head.nodes[n]["_body"]}
        self.edited = edited
        self.nodes: dict[str, dict] = {}          # every node that differs, by key
        self.edges: dict[tuple[str, str, str], dict] = {}
        self._nodes()
        self._edges()

    def key(self, old_id: str) -> str:
        """The id a base node goes by in the comparison: its new id, or its own if it is gone."""
        new = self.match.get(old_id)
        if new:
            return new
        return f"{old_id} (이전)" if old_id in self.head.nodes else old_id

    def _nodes(self):
        for old_id, old in self.base.nodes.items():
            new_id = self.match.get(old_id)
            if new_id is None:
                self.nodes[self.key(old_id)] = {"status": "removed", "old": old, "new": None, "changes": []}
                continue
            new = self.head.nodes[new_id]
            changes = []
            if old["kind"] == "file":
                if old_id != new_id:
                    changes.append("moved")
                if new_id in self.edited:
                    changes.append("body")
            else:
                # A definition that only follows its file or class has not moved by itself.
                if self.match.get(old["parent"]) != new["parent"]:
                    changes.append("moved")
                if old["name"] != new["name"]:
                    changes.append("renamed")
                if old["kind"] == "class" and bases_of(self.base, old) != bases_of(self.head, new):
                    changes.append("bases")
                elif _signatures(old) != _signatures(new):
                    only_name = "renamed" in changes and _signatures(old, new["name"]) == _signatures(new)
                    if not only_name:
                        changes.append("signature")
                if _marks(old) != _marks(new):
                    changes.append("marks")
                if old["_body"] != new["_body"]:
                    changes.append("body")
            if changes:
                moved = "moved" in changes or "renamed" in changes
                self.nodes[new_id] = {"status": "moved" if moved else "modified", "old": old, "new": new, "changes": changes}
        for new_id, new in self.head.nodes.items():
            if new_id not in self.back:
                self.nodes[new_id] = {"status": "added", "old": None, "new": new, "changes": []}

    def _edges(self):
        base_edges = {}
        for (kind, a, b), edge in self.base.edges.items():
            base_edges[(kind, self.key(a), self.key(b))] = edge
        head_edges = self.head.edges
        self.kept = 0
        for key, edge in head_edges.items():
            old = base_edges.get(key)
            if old is None:
                if key[0] == "call" and self._was_unresolved(key):
                    continue
                self.edges[key] = {"status": "added", "old": None, "new": edge}
            else:
                self.kept += 1
        for key, edge in base_edges.items():
            if key not in head_edges:
                if key[0] == "call" and self._now_unresolved(key):
                    continue
                self.edges[key] = {"status": "removed", "old": edge, "new": None}
        self.base_edges = base_edges

    def _was_unresolved(self, key):
        """The call was there before, only its target could not be told: not a change in the code."""
        _, source, target = key
        old = self.back.get(source)
        return old is not None and self.head.nodes[target]["name"] in self.base.unresolved.get(old, ())

    def _now_unresolved(self, key):
        _, source, target = key
        node = self.head.nodes.get(target)
        name = node["name"] if node else target.rsplit(":", 1)[-1].rsplit(".", 1)[-1]
        return source in self.head.nodes and name in self.head.unresolved.get(source, ()) and target in self.head.nodes


def _signatures(node, name=None):
    sigs = node.get("variants") or [node["signature"]]
    if name:
        sigs = [re.sub(rf"\b{re.escape(node['name'])}\b", name, s, count=1) for s in sigs]
    return sorted(map(_plain, sigs))


def _plain(signature):
    """A signature without its layout. The order of words such as `static final` means nothing."""
    words = WORD.findall(signature)
    n = next((i for i, w in enumerate(words) if w not in MODIFIERS), len(words))
    return " ".join([*sorted(words[:n]), *words[n:]])


def _marks(node):
    """Decorators, annotations and the like. Words such as `static` stand in the signature already."""
    said = {w for s in node.get("variants") or [node["signature"]] for w in s.split()}
    return [" ".join(WORD.findall(m)) for m in node.get("marks", ()) if m not in said]


def bases_of(s, node):
    """What a type extends or implements, as written. Rust says it in separate blocks, whose order means nothing."""
    found = [t for p, i in node["_def"] for t in s.facts[p].defs[i].base_text]
    return sorted(found) if node["lang"] == "rust" else found
