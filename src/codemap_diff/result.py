"""Turns a comparison into the document that the report, the service and scripts read.

The same change is described at three levels, like a map at three scales: components, files, and
classes with functions. Every level lists what changed plus a little of what lies around it.
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict

from .compare import SCHEMA, Comparison, bases_of
from .components import Partition
from .extract import no_gc
from .facts import is_test
from .findings import find_all
from .headline import headline
from .source import Change

NEAR_COMPONENTS = 8             # unchanged neighbours shown around the changed ones
NEAR_FILES = 12
MAX_REFS = 30
MAX_CALLERS = 40


@no_gc
def to_dict(change: Change, c: Comparison) -> dict:
    view = _View(c, change)
    components, edges, moves, beyond = view.components()
    files, file_edges = view.files()
    symbols, symbol_edges = view.symbols()
    out = {
        "schema": SCHEMA,
        "title": change.title, "url": change.url, "repo": change.repo, "web": change.web, "number": change.number, "author": change.author,
        "base": {"commit": change.base.commit, "name": change.base_name}, "head": {"commit": change.head.commit, "name": change.head_name},
        "headline": [],
        "summary": view.summary(),
        "findings": find_all(c, change.head.sources, components, edges),
        "components": components, "component_edges": edges, "component_moves": moves, "components_beyond": beyond,
        "files": files, "file_edges": file_edges,
        "symbols": symbols, "symbol_edges": symbol_edges,
        "other_files": _other_files(c, change),
        "notes": change.notes,
    }
    out["headline"] = headline(out)
    return out


def level_of(node) -> str:
    return node["kind"] if node["kind"] in ("file", "class") else "function"


def verb(n) -> str:
    """What happened to a definition, in one word."""
    if n["status"] == "modified" and not is_structural(n):
        return "body"
    return "renamed" if n["status"] == "moved" and "moved" not in n["changes"] else n["status"]


def is_structural(n) -> bool:
    """Whether a changed node changed in itself: its place, name, signature or bases, not only its code."""
    return n["status"] != "modified" or n["changes"] != ["body"]


class _View:
    def __init__(self, c: Comparison, change: Change):
        self.c, self.change = c, change
        both = {*c.base.facts, *c.head.facts}
        hot = {node["path"] for n in c.nodes.values() for node in (n["old"], n["new"]) if node and node["path"] in both}
        self.code = Partition([p for p in both if not is_test(p)], [p for p in hot if not is_test(p)])
        self.tests = Partition([p for p in both if is_test(p)], [p for p in hot if is_test(p)], limit=4)
        self.folders = {self.code.of(p) for p in both if not is_test(p)}
        self.group: dict[str, str] = {}
        self.changed, self.inner_tests = [], []
        for k, n in sorted(c.nodes.items()):
            s, node = (c.head, n["new"]) if n["new"] else (c.base, n["old"])
            if node["path"] not in s.facts or node["kind"] != "file" and self._said_elsewhere(s, node):
                continue
            (self.inner_tests if node.get("form") == "tests" and not is_test(node["path"]) else self.changed).append((k, n))
        self.structural_files = {self.file_of(k) for k, n in self.changed if is_structural(n) and (n["new"] or n["old"])["kind"] != "file" or n["status"] != "modified"}

    def _said_elsewhere(self, s, node) -> bool:
        """A C function changes twice, where it is declared and where its code is. The code speaks for both."""
        if node.get("form") != "declaration":
            return False
        p, i = s.linker.code_of(*node["_def"][-1])
        id_ = s.linker.ids[p][i]
        return id_ != node["id"] and (id_ if s is self.c.head else self.c.key(id_)) in self.c.nodes

    def component(self, path: str) -> str:
        found = self.group.get(path)
        if found is None:
            found = (self.tests if is_test(path) else self.code).of(path)
            if is_test(path) and found in self.folders:      # tests that stand beside the code are still not the code
                found = f"{found} (테스트)" if found else "(테스트)"
            self.group[path] = found
        return found

    def file_of(self, id_: str) -> str:
        """The file a definition is shown in."""
        n = self.c.nodes.get(id_)
        if not n:
            return self.c.head.nodes[id_]["path"]
        return n["new"]["path"] if n["new"] else self.c.key(n["old"]["path"])

    def node(self, id_: str) -> dict:
        n = self.c.nodes.get(id_)
        return (n["new"] or n["old"]) if n else self.c.head.nodes[id_]

    def refs(self, keys) -> list:
        """The single links behind a changed line of the map, as [kind, source, target, line]."""
        rank = {"inherit": 0, "import": 1, "call": 2}
        out = []
        for key in sorted(keys, key=lambda k: (rank[k[0]], k))[:MAX_REFS]:
            edge = self.c.edges[key]["new"] or self.c.edges[key]["old"]
            out.append([*key, edge["lines"][0] if edge["lines"] else 0])
        return out

    # -- components --------------------------------------------------------------------------------
    def components(self):
        c, group = self.c, self.component
        before, after = self._links(c.base), self._links(c.head)
        added, removed = defaultdict(list), defaultdict(list)
        for key, e in c.edges.items():
            s, side = (c.head, added) if e["status"] == "added" else (c.base, removed)
            edge = e["new"] or e["old"]
            pair = group(s.nodes[edge["source"]]["path"]), group(s.nodes[edge["target"]]["path"])
            if pair[0] != pair[1]:
                side[pair].append(key)
        files = defaultdict(lambda: {"base": 0, "head": 0})
        only_tests = defaultdict(lambda: True)
        for s, side in ((c.base, "base"), (c.head, "head")):
            for p in s.facts:
                files[group(p)][side] += 1
                only_tests[group(p)] &= is_test(p)

        counts, moves = defaultdict(lambda: defaultdict(Counter)), defaultdict(Counter)
        for _key, n in self.changed:
            level = level_of(n["new"] or n["old"])
            old, new = n["old"] and group(n["old"]["path"]), n["new"] and group(n["new"]["path"])
            if old and new and old != new:
                counts[new][level]["moved_in"] += 1
                counts[old][level]["moved_out"] += 1
                moves[(old, new)][level] += 1
            else:
                counts[new or old][level][verb(n) if level != "file" else n["status"]] += 1

        status = {}
        for id_ in files:
            f = files[id_]
            status[id_] = "added" if not f["base"] else "removed" if not f["head"] else "modified" if id_ in counts else "same"
        pairs = {}
        for pair in set(before) | set(after):
            n, m, plus, minus = before[pair], after[pair], added.get(pair, ()), removed.get(pair, ())
            pairs[pair] = "added" if not n else "removed" if not m else "changed" if plus or minus else "same"
        linked = {x for pair, what in pairs.items() if what != "same" for x in pair}
        near = Counter()
        for (x, y) in pairs:
            for one, other in ((x, y), (y, x)):
                if one in counts and not only_tests[one] and other not in counts and other not in linked and not only_tests[other]:
                    near[other] += before[(x, y)] + after[(x, y)]
        context = {k for k, _ in sorted(near.items(), key=lambda kv: (-kv[1], kv[0]))[:NEAR_COMPONENTS]}
        shown = {x for x in files if x in counts or x in linked or x in context}

        leading = defaultdict(Counter)                       # the classes others use most say best what a component is
        for (_kind, a, b) in c.head.edges:
            node = c.head.nodes[b]
            if node["kind"] == "class" and c.head.nodes[a]["path"] != node["path"] and not is_test(node["path"]):
                leading[group(node["path"])][node["name"]] += 1
        nodes = [{
            "id": id_, "status": status[id_], "test": only_tests[id_], "context": id_ in context, "files": files[id_],
            "counts": {k: dict(sorted(v.items())) for k, v in sorted(counts[id_].items())} if id_ in counts else {},
            "structural": status[id_] in ("added", "removed") or id_ in counts and any(set(v) - ({"body"} if k != "file" else {"modified"}) for k, v in counts[id_].items()),
            "leading": [n for n, _ in sorted(leading[id_].items(), key=lambda kv: (-kv[1], kv[0]))[:4]],
        } for id_ in sorted(shown)]
        edges = []
        for (x, y), what in sorted(pairs.items()):
            if x in shown and y in shown:
                plus, minus = added.get((x, y), ()), removed.get((x, y), ())
                edge = {"source": x, "target": y, "status": what, "base": before[(x, y)], "head": after[(x, y)], "test": only_tests[x] or only_tests[y]}
                if what != "same":
                    edge.update(plus=len(plus), minus=len(minus), added=self.refs(plus), removed=self.refs(minus))
                    if not plus and not minus:
                        edge["moved"] = True                 # the code is the same, only the files changed places
                edges.append(edge)
        moved = [{"source": x, "target": y, **{k: v for k, v in sorted(n.items())}} for (x, y), n in sorted(moves.items())]
        return nodes, edges, moved, len(files) - len(shown)

    def _links(self, s) -> Counter:
        """How many links lead from one component to another."""
        out = Counter()
        where = {id_: self.component(node["path"]) for id_, node in s.nodes.items()}
        for (_kind, a, b) in s.edges:
            x, y = where[a], where[b]
            if x != y:
                out[(x, y)] += 1
        return out

    # -- files -------------------------------------------------------------------------------------
    def files(self):
        c = self.c
        changed = {k for k, n in self.changed if (n["new"] or n["old"])["kind"] == "file"}
        plus, minus = defaultdict(list), defaultdict(list)
        for key, e in c.edges.items():
            x, y = self.file_of(key[1]), self.file_of(key[2])
            changed.update((x, y) if x != y else ())
            if x != y:
                (plus if e["status"] == "added" else minus)[(x, y)].append(key)
        links, users = {}, defaultdict(set)
        for s, side in ((c.base, "base"), (c.head, "head")):
            pairs = links[side] = Counter()
            for (_kind, a, b) in s.edges:
                x, y = s.nodes[a]["path"], s.nodes[b]["path"]
                if x != y:
                    if s is c.base:
                        x, y = c.key(x), c.key(y)
                    if x in changed or y in changed:
                        pairs[(x, y)] += 1
                        if s is c.head:
                            users[y].add(x)
        near = Counter()
        for pairs in links.values():
            for (x, y), n in pairs.items():
                for one, other in ((x, y), (y, x)):
                    if one in changed and other not in changed and not is_test(one) and not is_test(other):
                        near[other] += n
        context = {k for k, _ in sorted(near.items(), key=lambda kv: (-kv[1], kv[0]))[:NEAR_FILES]}
        shown = changed | context

        nodes = []
        for key in sorted(shown):
            n = c.nodes.get(key)
            old, new = (n["old"], n["new"]) if n else (c.base.nodes.get(c.back.get(key)), c.head.nodes.get(key))
            node = new or old
            by = sorted(users.get(key, ()), key=lambda p: (is_test(p), p))
            item = {
                "id": key, "path": node["path"], "component": self.component(node["path"]), "status": n["status"] if n else "same",
                "structural": key in self.structural_files or key in {x for pair in (*plus, *minus) for x in pair[:1]}, "context": key in context,
                "test": is_test(node["path"]), "lang": node["lang"], "doc": node["doc"], "loc": {"base": old["loc"] if old else None, "head": new["loc"] if new else None},
                "users": by[:MAX_REFS], "user_count": len(by),
            }
            if old and new and old["path"] != new["path"]:
                item["old_path"], item["old_component"] = old["path"], self.component(old["path"])
            if node["path"] in self.change.status:
                item["diff"] = hashlib.sha256(node["path"].encode()).hexdigest()       # how GitHub names a file in a pull request
            nodes.append(item)
        edges = []
        for x, y in sorted(set(links["base"]) | set(links["head"]) | set(plus) | set(minus)):
            if x in shown and y in shown:
                a, b = plus.get((x, y), ()), minus.get((x, y), ())
                n, m = links["base"][(x, y)], links["head"][(x, y)]
                edge = {"source": x, "target": y, "status": "added" if a and not n else "removed" if b and not m else "changed" if a or b else "same", "base": n, "head": m}
                if a or b:
                    edge.update(plus=len(a), minus=len(b), added=self.refs(a), removed=self.refs(b))
                edges.append(edge)
        return nodes, edges

    # -- classes and functions -----------------------------------------------------------------------
    def symbols(self):
        c = self.c
        ids = {k for k, n in self.changed if (n["new"] or n["old"])["kind"] != "file"}
        changed = set(ids)
        for (kind, a, b) in c.edges:
            if kind != "import":
                ids.update((a, b))
        context = set()
        for id_ in sorted(changed):                          # who is touched by a changed signature
            n = c.nodes[id_]
            if n["new"] and n["old"] and is_structural(n) and not is_test(n["new"]["path"]):
                callers = [a for (kind, a, _b), _e in c.head.incoming(id_) if kind == "call" and a not in ids and not is_test(a.split("::")[0])]
                context.update(sorted(callers)[:4])
            if "moved" in n["changes"]:
                was = c.key(n["old"]["parent"])              # the place it came from
                if was in c.nodes or was in c.head.nodes:
                    ids.add(was)
        ids |= context
        for id_ in list(ids):                                # the class of every method shown
            node = self.node(id_)
            while node["kind"] == "method":
                id_ = self.parent_of(id_)
                if id_ not in ids:
                    ids.add(id_)
                node = self.node(id_)
        out = [self._symbol(id_, id_ in context) for id_ in sorted(ids)]
        edges = []
        for (kind, a, b), e in sorted(c.edges.items()):
            if kind != "import":
                edges.append(_link(kind, a, b, e["status"], e["new"] or e["old"]))
        for (kind, a, b), edge in sorted(c.head.edges.items()):
            if kind != "import" and a in ids and b in ids and (a in changed or b in changed) and (kind, a, b) not in c.edges:
                edges.append(_link(kind, a, b, "same", edge))
        return out, edges

    def parent_of(self, id_: str) -> str:
        node = self.node(id_)
        return node["parent"] if id_ in self.c.head.nodes else self.c.key(node["parent"])

    def _symbol(self, id_, context) -> dict:
        c = self.c
        n = c.nodes.get(id_)
        old, new = (n["old"], n["new"]) if n else (None, c.head.nodes[id_])
        node = new or old
        item = {"id": id_, "kind": node["kind"], "name": node["name"], "file": self.file_of(id_), "status": n["status"] if n else "same", "test": is_test(node["path"])}
        if context:
            item["context"] = True
        if node["kind"] == "file":                           # code of the file itself, outside every function
            return item
        parent = self.parent_of(id_)
        item["parent"] = parent if parent != item["file"] else None
        if node.get("form"):
            item["form"] = node["form"]
        if n:
            item["changes"], item["structural"] = n["changes"], is_structural(n)
        if node["doc"]:
            item["doc"] = node["doc"]
        for name, side in (("old", old), ("new", new)):
            if side:
                item[name] = {k: v for k, v in (
                    ("path", side["path"]), ("line", side["line"]), ("end", side["end_line"]), ("signature", side["signature"]), ("marks", side.get("marks")), ("variants", side.get("variants")),
                    ("bases", bases_of(c.base if side is old else c.head, side) if n and "bases" in n["changes"] else None),
                ) if v}
        if old and new and old["name"] != new["name"]:
            item["old_name"] = old["name"]
        if old and new and old["path"] != new["path"]:
            item["old_file"] = c.key(old["path"])
        if old and new and "moved" in n["changes"] and old["parent"] != old["path"]:
            item["old_parent"] = c.key(old["parent"])
        if new and new["kind"] == "class":
            own = [i for i in c.head.linker.members.get(new["_def"][-1], {}).values()]
            item["kept"] = sum(1 for i in own if c.head.linker.ids[new["path"]][i] not in c.nodes)
        if new and not item["test"]:
            callers = sorted((is_test(a.split("::")[0]), a not in c.nodes, a, e["lines"][0]) for (kind, a, _b), e in c.head.incoming(new["id"]) if kind != "import")
            if callers:
                item["callers"], item["caller_count"] = [[a, line] for _t, _c, a, line in callers[:MAX_CALLERS]], len(callers)
        return item

    # -- numbers -------------------------------------------------------------------------------------
    def summary(self) -> dict:
        out = {"code": defaultdict(Counter), "test": defaultdict(Counter)}
        for _key, n in self.changed:
            node = n["new"] or n["old"]
            level = level_of(node)
            out["test" if is_test(node["path"]) else "code"][level][verb(n) if level != "file" else n["status"]] += 1
        for _key, n in self.inner_tests:
            out["test"]["class"][verb(n)] += 1
        links = {"code": defaultdict(Counter), "test": defaultdict(Counter)}
        for (kind, a, _b), e in self.c.edges.items():
            links["test" if is_test(a.split("::")[0]) else "code"][kind][e["status"]] += 1
        return {
            **{side: {**{k: dict(sorted(v.items())) for k, v in sorted(out[side].items())}, "links": {k: dict(sorted(v.items())) for k, v in sorted(links[side].items())}} for side in out},
            "files_changed": len(self.change.status), "languages": sorted({self.c.head.nodes[p]["lang"] for p in self.c.head.facts}),
            "size": {"base": len(self.c.base.facts), "head": len(self.c.head.facts)},
        }


def _link(kind, a, b, status, edge) -> dict:
    out = {"kind": kind, "source": a, "target": b, "status": status, "line": edge["lines"][0] if edge["lines"] else 0}
    if edge.get("confidence") == "inferred":
        out["inferred"] = True
    return out


WHY = {"binary": "텍스트가 아님", "minified": "압축된 코드", "nested too deeply": "너무 깊게 중첩된 코드"}


def _other_files(c, change) -> list[dict]:
    """Changed files that were not compared, or only in part, and why. Nothing is left out in silence."""
    out = []
    for path, status in sorted(change.status.items()):
        side = c.base if status == "D" else c.head
        if path in side.facts:
            if side.facts[path].error:
                out.append({"path": path, "status": status, "why": "읽지 못한 문법이 일부 있음", "partly": True})
        else:
            why = side.skipped.get(path, "")
            size = re.fullmatch(r"larger than (\d+) MB", why)
            out.append({"path": path, "status": status, "why": f"{size[1]}MB가 넘음" if size else WHY.get(why, "읽다가 오류가 남" if why else "")})
    return out
