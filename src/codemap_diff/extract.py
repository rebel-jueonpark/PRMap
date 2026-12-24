"""Reads a source tree and returns its structure. Source code is only parsed, never run."""
from __future__ import annotations

import functools
import gc
import os
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path, PurePosixPath

from . import lang
from .facts import Facts, decoded, is_test, readable
from .link import Linker

SCHEMA = "codemap.structure/1"
MAX_BYTES = 2_000_000            # larger files are generated data far more often than code
SKIP_DIRS = {".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv", ".tox", ".mypy_cache", ".pytest_cache", ".idea"}


def no_gc(work):
    """Millions of small tuples are built and none of them form cycles: the collector only slows this down."""
    @functools.wraps(work)
    def quick(*args, **kwargs):
        was_on = gc.isenabled()
        gc.disable()
        try:
            return work(*args, **kwargs)
        finally:
            if was_on:
                gc.enable()
    return quick


def parse_one(job: tuple[str, bytes, bool]) -> Facts | tuple[str, str]:
    path, src, keep = job
    try:
        text = decoded(src)
        return lang.parse(path, src if text is None else text.encode(), keep)
    except RecursionError:
        return path, "nested too deeply"
    except Exception as e:                      # one odd file must not stop the whole run
        return path, f"{type(e).__name__}: {e}"


def parse_all(sources: dict[str, bytes], jobs: int | None = None, known: dict[str, Facts] | None = None, keep: set[str] = frozenset()):
    """Facts for every file in a known language, plus the files that were skipped and why.

    `known` holds facts from an earlier run; `keep` names the files whose code is compared later.
    """
    facts, skipped, todo = {}, {}, []
    for path in sorted(sources):
        src = sources[path]
        if not lang.language_of(path):
            continue
        if known and path in known:
            facts[path] = known[path]
        elif len(src) > MAX_BYTES:
            skipped[path] = f"larger than {MAX_BYTES // 1_000_000} MB"
        elif b"\0" in src[:8000]:
            skipped[path] = "binary"
        elif len(src) > 20_000 and src.count(b"\n") * 1000 < len(src):
            skipped[path] = "minified"
        else:
            todo.append((path, src, path in keep))
    jobs = jobs or min(os.cpu_count() or 1, 8)
    if jobs > 1 and len(todo) > 200:
        # Big files first, so that no worker is left with one at the end.
        todo.sort(key=lambda job: -len(job[1]))
        with ProcessPoolExecutor(jobs) as pool:
            results = list(pool.map(parse_one, todo, chunksize=16))
    else:
        results = map(parse_one, todo)
    for result in results:
        if isinstance(result, Facts):
            facts[result.path] = result
        else:
            skipped[result[0]] = result[1]
    return dict(sorted(facts.items())), skipped


def read_tree(root: Path) -> tuple[dict[str, bytes], list[str]]:
    """Every regular file below root. Links are not followed."""
    sources, others = {}, []
    root = Path(root)
    for folder, names, files in os.walk(root, followlinks=False):
        names[:] = sorted(n for n in names if n not in SKIP_DIRS and not os.path.islink(os.path.join(folder, n)))
        for name in sorted(files):
            full = os.path.join(folder, name)
            if os.path.islink(full) or not os.path.isfile(full):
                continue
            path = readable(os.fsencode(PurePosixPath(os.path.relpath(full, root).replace(os.sep, "/")).as_posix()))
            if lang.language_of(path) or lang.is_config(path):
                with open(full, "rb") as fh:
                    sources[path] = fh.read()
            else:
                others.append(path)
    return sources, others


@no_gc
def extract(root: str | Path, jobs: int | None = None) -> dict:
    """The structure of a source tree as plain data, ready for json.dumps()."""
    sources, others = read_tree(Path(root))
    facts, skipped = parse_all(sources, jobs)
    return build(facts, sorted([*sources, *others]), skipped, sources).to_dict()


class Structure:
    """Nodes and edges of one version of a repository."""

    def __init__(self, facts: dict[str, Facts], files: list[str], skipped: dict[str, str]):
        self.facts, self.files, self.skipped = facts, files, skipped
        self.nodes: dict[str, dict] = {}
        self.edges: dict[tuple[str, str, str], dict] = {}
        self.externals: dict[str, set[str]] = {}
        self.missing: list[dict] = []
        self.unresolved: dict[str, set[str]] = {}        # node id -> names of calls that lead nowhere
        self.counts = {"calls": 0, "linked": 0, "external": 0}
        self._incoming = None

    def incoming(self, target: str):
        """Edges that end at a node, as ((kind, source, target), edge)."""
        if self._incoming is None:
            self._incoming = {}
            for key, edge in self.edges.items():
                self._incoming.setdefault(key[2], []).append((key, edge))
        return self._incoming.get(target, ())

    def to_dict(self) -> dict:
        nodes = []
        for node in self.nodes.values():
            nodes.append({k: v for k, v in node.items() if k[0] != "_"})
        return {
            "schema": SCHEMA,
            "languages": sorted({self.nodes[p]["lang"] for p in self.facts}),
            "nodes": nodes,
            "edges": [self.edges[k] for k in sorted(self.edges)],
            "externals": [{"name": k, "files": sorted(v)} for k, v in sorted(self.externals.items())],
            "missing": self.missing,
            "skipped": [{"path": k, "reason": v} for k, v in sorted(self.skipped.items())],
            "stats": {"files": len(self.files), "parsed": len(self.facts), **self.counts},
        }


def build(facts: dict[str, Facts], files: list[str], skipped: dict[str, str], sources: dict[str, bytes] | None = None) -> Structure:
    s = Structure(facts, files, skipped)
    configs = {p: b for p, b in (sources or {}).items() if lang.is_config(p)}
    linker = Linker(facts, set(files), lang.RULES, configs)
    s.linker = linker
    plain_c = not any(f.lang == "cpp" and lang.label_of(p, True) == "cpp" for p, f in facts.items())
    for path in files:
        f = facts.get(path)
        s.nodes[path] = {
            "id": path, "kind": "file", "name": path.rsplit("/", 1)[-1], "path": path, "parent": None,
            "lang": lang.label_of(path, plain_c) if f or lang.language_of(path) else None, "line": 1, "end_line": f.loc if f else None, "signature": None,
            "doc": f.doc if f else "", "loc": f.loc if f else None, "test": is_test(path), "_body": f.body if f else "",
        }
        if not f:
            continue
        ids = linker.ids[path]
        for i, d in enumerate(f.defs):
            id_ = ids[i]
            old = s.nodes.get(id_)
            node = {
                "id": id_, "kind": d.kind, "name": d.name, "path": path, "parent": ids[d.parent] if d.parent >= 0 else path, "lang": s.nodes[path]["lang"],
                "line": d.line, "end_line": d.end, "signature": d.sig, "doc": d.doc,
            }
            if d.form:
                node["form"] = d.form
            variants = [d.sig]
            if old:                                   # the same name twice: one node, every signature
                variants = [*old.get("variants", [old["signature"]]), d.sig]
                node["variants"] = variants
                node["doc"] = d.doc or old["doc"]
                node["_body"] = old["_body"] + d.body
                node["_def"] = old["_def"] + [(path, i)]
            else:
                node["_body"], node["_def"] = d.body, [(path, i)]
            if d.marks:
                node["marks"] = list(d.marks)
            s.nodes[id_] = node
    link_declarations(s, linker)
    link_imports(s, linker)
    link_bases(s, linker)
    link_calls(s, linker)
    return s


def add_edge(s, kind, source, target, line, **more):
    if source == target:
        return
    edge = s.edges.get((kind, source, target))
    if edge is None:
        edge = s.edges[(kind, source, target)] = {"kind": kind, "source": source, "target": target, "lines": [], **more}
    elif more.get("confidence") == "exact":
        edge["confidence"] = "exact"
    for n in line if isinstance(line, tuple) else (line,):
        if n not in edge["lines"] and len(edge["lines"]) < 20:
            edge["lines"].append(n)
    return edge


def link_imports(s, linker):
    for path, f in s.facts.items():
        rule = linker.rule(path)
        used: dict[str, list] = {}
        for imp in f.imports:
            targets = [t for t in rule.target_files(path, imp) if t in s.nodes]
            for target in targets:
                if target != path:
                    used.setdefault(target, []).append(imp)
            outside = None if targets else rule.external(path, imp)
            if outside:
                s.externals.setdefault(outside, set()).add(path)
            elif rule.missing(path, imp):
                s.missing.append({"path": path, "line": imp.line, "module": ("." * imp.level if f.lang == "python" else "") + imp.module, "name": imp.name, "text": rule.spell(imp)})
        for target, imps in used.items():
            edge = add_edge(s, "import", path, target, tuple(i.line for i in imps))
            edge["names"] = sorted({i.name for i in imps if i.name})
            if all(i.typing for i in imps):
                edge["typing"] = True                # only the type checker needs it
            if all(i.scope >= 0 and f.defs[i.scope].kind != "class" for i in imps):
                edge["lazy"] = True                  # only inside functions, so not while loading


def link_declarations(s, linker):
    """A function declared in a header, or ahead of its code: calls lead to the code, so this says which code that is."""
    for path, f in s.facts.items():
        for i, d in enumerate(f.defs):
            if d.form == "declaration":
                p, k = linker.code_of(path, i)
                here, there = linker.ids[path][i], linker.ids[p][k]
                if here != there:
                    s.nodes[here]["definition"] = there


def link_bases(s, linker):
    for path, f in s.facts.items():
        ids, rule = linker.ids[path], linker.rule(path)
        for i, d in enumerate(f.defs):
            if d.kind == "class":
                for p, k in linker.bases(path, i):
                    if rule.needed(path, p):
                        add_edge(s, "inherit", ids[i], linker.ids[p][k], d.line)


def link_calls(s, linker):
    counts = s.counts
    for path, f in s.facts.items():
        ids = linker.ids[path]
        for scope, expr, lines in f.calls:
            counts["calls"] += len(lines)
            source = ids[scope] if scope >= 0 else path
            found = linker.callee(path, scope, expr)
            if found is None:
                expr = expr[1] if expr[0] == "g" else expr
                name = expr[2] if expr[0] == "a" else expr[1] if expr[0] == "n" else None
                if name:
                    s.unresolved.setdefault(source, set()).add(name)
            elif found == "external":
                counts["external"] += len(lines)
            else:
                counts["linked"] += len(lines)
                p, i, sure = found
                add_edge(s, "call", source, linker.ids[p][i], lines, confidence=sure)
