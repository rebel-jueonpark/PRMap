"""What a reviewer should look at first. Every finding is worked out from the two structures."""
from __future__ import annotations

from collections import Counter, defaultdict, deque

from .calls import calls_on, fits
from .extract import is_test


def find_all(c, sources: dict[str, bytes], components: list[dict], edges: list[dict]) -> list[dict]:
    """Ordered by how likely each one needs action. level: "check" or "note"."""
    kept = {p["id"] for p in components if p["status"] not in ("added", "removed")}
    found = [
        dangling_imports(c), dangling_calls(c), broken_calls(c, sources), missing_overrides(c), stale_overrides(c), new_cycles(c), new_packages(c),
        mutual_dependencies(edges), new_dependencies(edges, kept), lost_dependencies(edges, kept), gone_names(c), changed_bases(c), wide_changes(c),
    ]
    return [f for f in found if f["items"]]


def finding(kind, level, title, why, items, limit=40):
    return {"kind": kind, "level": level, "title": title, "why": why, "count": len(items), "items": items[:limit]}


def short(id_):
    return id_.split("::", 1)[-1] if "::" in id_ else id_.rsplit("/", 1)[-1]


def import_word(c, items):
    return "include" if items and all(c.head.nodes[i["node"]]["lang"] in ("c", "cpp") for i in items) else "import"


def dangling_imports(c):
    before = {(c.match.get(m["path"], m["path"]), m["module"], m["name"]) for m in c.base.missing}
    generated = {m["module"] for m in c.base.missing if m["name"] is None} | {m["module"] for m in c.base.missing}
    items = []
    for m in c.head.missing:
        key = (m["path"], m["module"], m["name"])
        if key not in before and not (m["path"] not in c.back and m["module"] in generated):
            items.append({"text": m["text"], "node": m["path"], "path": m["path"], "line": m["line"], "side": "new"})
    return finding("dangling-import", "check", f"없는 것을 {import_word(c, items)}함", "PR 이후 코드에서 찾을 수 없습니다. 빌드할 때 만들어지는 파일이면 괜찮습니다.", items)


def dangling_calls(c):
    """Only where no compiler would find them first."""
    items = []
    for (kind, a, b), e in c.edges.items():
        if kind != "call" or e["status"] != "removed" or a not in c.head.nodes or b in c.head.nodes or c.head.nodes[a]["lang"] not in ("python", "typescript", "javascript"):
            continue
        name = c.nodes[b]["old"]["name"]
        if name in c.head.unresolved.get(a, ()) and c.nodes[b]["old"]["kind"] != "class":
            items.append({"text": f"{short(a)} → {short(b)}", "node": a, "path": c.head.nodes[a]["path"], "line": c.head.nodes[a]["line"], "side": "new"})
    return finding("dangling-call", "check", "삭제된 함수를 아직 부르는 것으로 보임", "같은 이름의 호출이 PR 이후에도 남아 있는데, 부르던 대상은 삭제되었습니다.", items)


def callers_of(s, target):
    return [(a, e) for (kind, a, b), e in s.incoming(target) if kind == "call"]


def broken_calls(c, sources):
    items = []
    for id_, n in c.nodes.items():
        old, new = n["old"], n["new"]
        if not old or not new or new["lang"] != "python" or new["kind"] == "class" or "signature" not in n["changes"] or len(new["_def"]) != 1:
            continue
        p, i = new["_def"][0]
        d = c.head.facts[p].defs[i]
        params = d.params or []
        method = d.kind == "method" and not any("staticmethod" in m for m in d.marks)
        callers = [(a, e, new["name"]) for a, e in callers_of(c.head, id_)]
        if new["name"] == "__init__" and new["parent"] in c.head.nodes:
            cls = new["parent"]
            callers += [(a, e, c.head.nodes[cls]["name"]) for a, e in callers_of(c.head, cls)]
        for a, e, name in callers:
            path = c.head.nodes[a]["path"]
            if path not in sources or c.head.nodes[path]["lang"] != "python":
                continue
            for line, positional, keywords in calls_on(sources[path], name, e["lines"]):
                why = fits(params, positional, keywords, method)
                if why:
                    items.append({"text": f"{short(a)} → {short(id_)}: {why}", "node": id_, "path": path, "line": line, "side": "new", "sure": e.get("confidence") == "exact"})
    items.sort(key=lambda x: (is_test(x["path"]), x["path"], x["line"]))
    return finding("broken-call", "check", "바뀐 시그니처와 맞지 않는 호출", "함수의 인자가 바뀌었는데 이 호출은 예전 모양 그대로입니다.", items)


def subclasses(s, cls):
    out, todo = [], [cls]
    seen = {cls}
    while todo:
        for (kind, a, _), _e in s.incoming(todo.pop()):
            if kind == "inherit" and a not in seen:
                seen.add(a)
                out.append(a)
                todo.append(a)
    return out


def _method(s, cls, name):
    """The definition a class really uses for this method name."""
    p, i = s.nodes[cls]["_def"][-1]
    found = s.linker.class_member(p, i, name)
    return s.linker.ids[found[1]][found[2]] if found and found[0] == "D" else None


def missing_overrides(c):
    items = []
    for id_, n in c.nodes.items():
        new = n["new"]
        if not new or new["kind"] != "method" or not any("abstractmethod" in m for m in new.get("marks", ())):
            continue
        if n["old"] and any("abstractmethod" in m for m in n["old"].get("marks", ())):
            continue
        for sub in subclasses(c.head, new["parent"]):
            has_children = any(k == "inherit" for (k, _a, _b), _e in c.head.incoming(sub))
            if _method(c.head, sub, new["name"]) == id_ and not has_children and not _is_abstract(c.head, sub):
                node = c.head.nodes[sub]
                items.append({"text": f"{short(sub)}에 {new['name']} 구현이 없음", "node": sub, "path": node["path"], "line": node["line"], "side": "new"})
    return finding("missing-override", "check", "새 추상 메서드를 구현하지 않은 하위 클래스", "객체를 만들 때 오류가 납니다.", items)


def _is_abstract(s, cls):
    prefix = cls + "."
    p = s.nodes[cls]["path"]
    return any(id_.startswith(prefix) and any("abstractmethod" in m for m in d.marks) for id_, d in zip(s.linker.ids[p], s.facts[p].defs))


def stale_overrides(c):
    """A method's parameters changed, but a subclass still overrides it with the old ones."""
    items = []
    for id_, n in c.nodes.items():
        old, new = n["old"], n["new"]
        if not old or not new or new["lang"] != "python" or new["kind"] != "method" or "signature" not in n["changes"] or new["name"].startswith("__"):
            continue
        before, after = _names(c.base, old), _names(c.head, new)
        if before == after or before is None or after is None:
            continue
        for sub in subclasses(c.head, new["parent"]):
            own = c.head.nodes.get(f"{sub}.{new['name']}")
            if own and own["id"] not in c.nodes and _names(c.head, own) != after:
                lost = [x for x in after if x not in (_names(c.head, own) or ())]
                if lost and not _takes_any(c.head, own):
                    items.append({"text": f"{short(own['id'])}에 {', '.join(lost[:4])} 없음", "node": own["id"], "path": own["path"], "line": own["line"], "side": "new"})
    return finding("stale-override", "check", "상위 메서드의 인자가 바뀌었는데 그대로인 재정의", "상위 클래스와 하위 클래스의 메서드 모양이 달라졌습니다.", items)


def _names(s, node):
    if len(node["_def"]) != 1:
        return None
    p, i = node["_def"][0]
    params = s.facts[p].defs[i].params
    return None if params is None else [x.name for x in params if x.kind not in ("*", "**")]


def _takes_any(s, node):
    p, i = node["_def"][0]
    return any(x.kind == "**" for x in s.facts[p].defs[i].params or ())


LOADED_IN_ORDER = {"python", "typescript", "javascript", "c", "cpp"}       # elsewhere files of a package may freely use each other


def new_cycles(c):
    """Files that came to import each other. Type-only and in-function imports do not count.

    Files that reach each other in both directions form a knot. An old knot that merely got a new file
    is no news. A knot is news if it is new, or if it ties together files that were apart.
    """
    def graph(s):
        out = defaultdict(set)
        for (kind, a, b), e in s.edges.items():
            if kind == "import" and not e.get("typing") and not e.get("lazy") and s.nodes[a]["lang"] in LOADED_IN_ORDER:
                out[a].add(b)
        return out

    now = graph(c.head)
    fresh = sorted((a, b) for (kind, a, b), e in c.edges.items() if kind == "import" and e["status"] == "added" and b in now.get(a, ()))
    knot = _knots(now) if fresh else {}
    fresh = [(a, b) for a, b in fresh if a in knot and knot[a] == knot.get(b)]
    before = _knots(graph(c.base)) if fresh else {}

    def origin(x):
        old = c.back.get(x)
        return ("knot", before[old]) if old in before else ("file", x)

    loops, joined, items = [], {}, []
    for a, b in fresh:
        loop = _path(now, b, a)
        olds = {origin(x) for x in loop if x in c.back}
        if len(olds) != 1 or next(iter(olds))[0] != "knot":
            loops.append((len(loop), a, loop))

    def root(x):
        while x in joined:
            x = joined[x]
        return x

    for _length, a, loop in sorted(loops):                   # the shortest loops that explain every knot
        roots = sorted({root(origin(x)) for x in loop})
        if len(roots) > 1:
            joined.update(dict.fromkeys(roots[1:], roots[0]))
            line = c.edges[("import", a, loop[0])]["new"]["lines"][0]
            items.append({"text": " → ".join(short(x) for x in [a, *loop]), "node": a, "path": a, "line": line, "side": "new", "nodes": loop})
    word = import_word(c, items)
    return finding("cycle", "check", f"새로 생긴 순환 {word}", f"서로를 {word}하게 되어 불러오는 순서에 따라 오류가 날 수 있습니다.", items)


def _knots(graph) -> dict:
    """The files that can reach each other, as file -> number of its group. Files outside any group are left out."""
    order, low, group, stack, done = {}, {}, {}, [], set()
    for start in sorted(graph):
        if start in order:
            continue
        order[start] = low[start] = len(order)
        stack.append(start)
        work = [(start, iter(sorted(graph[start])))]
        while work:
            x, rest = work[-1]
            for y in rest:
                if y not in order:
                    order[y] = low[y] = len(order)
                    stack.append(y)
                    work.append((y, iter(sorted(graph.get(y, ())))))
                    break
                if y not in done:
                    low[x] = min(low[x], order[y])
            else:
                work.pop()
                if work:
                    low[work[-1][0]] = min(low[work[-1][0]], low[x])
                if low[x] == order[x]:
                    k = stack.index(x)
                    done.update(stack[k:])
                    if len(stack) - k > 1:
                        group.update(dict.fromkeys(stack[k:], order[x]))
                    del stack[k:]
    return group


def _path(graph, start, goal, limit=20000):
    """The shortest way from start to goal, or None."""
    came, todo = {start: None}, deque([start])
    while todo and len(came) < limit:
        x = todo.popleft()
        if x == goal:
            out = []
            while x is not None:
                out.append(x)
                x = came[x]
            return out[::-1]
        for y in sorted(graph.get(x, ())):
            if y not in came:
                came[y] = x
                todo.append(y)
    return None


def new_packages(c):
    items = []
    for name, files in sorted(c.head.externals.items()):
        if name not in c.base.externals:
            where = min(files, key=lambda p: (is_test(p), p))
            items.append({"text": f"{name} ({'테스트 ' if is_test(where) else ''}파일 {len(files)}개)", "node": where, "path": where, "line": 1, "side": "new"})
    return finding("new-package", "check", "처음 쓰는 외부 패키지", "이 저장소의 다른 곳에서는 쓰지 않던 패키지입니다.", items)


def gone_names(c):
    """Public names that are no longer where other repositories would import them from."""
    known = {}

    def public(path):
        """The names of a base file that others may use, and whether each can still be found where it was."""
        if path not in known:
            linker, f = c.base.linker, c.base.facts[path]
            before, after = linker.rule(path), c.head.linker.rules.get(f.lang)
            address = before.address(path)
            known[path] = {name: bool(after and after.at(address, name)) for name, i in linker.top.get(path, {}).items() if before.public(path, f.defs[i])}
        return known[path]

    items, lost = [], defaultdict(list)
    for id_, n in sorted(c.nodes.items()):
        old, new = n["old"], n["new"]
        if not old or old["kind"] not in ("class", "function") or is_test(old["path"]) or old["parent"] != old["path"] or "/." in "/" + old["path"]:
            continue
        if new and new["path"] == old["path"] and new["name"] == old["name"]:
            continue
        if new is None or "moved" in n["changes"] or "renamed" in n["changes"]:
            if public(old["path"]).get(old["name"], True):
                continue                                 # it was not public, or the old address still works
            if new is None and old["path"] not in c.match:
                lost[old["path"]].append(old["name"])
                continue
            where = f" → {new['path']}" if new and new["path"] != old["path"] else f" → {new['name']}" if new else " (삭제)"
            items.append({"text": f"{old['name']}{where}", "node": id_, "path": old["path"], "line": old["line"], "side": "old"})
    for path, names in sorted(lost.items()):
        some = ", ".join(names[:3]) + (f" 외 {len(names) - 3}개" if len(names) > 3 else "")
        items.append({"text": f"{some} ({short(path)} 삭제)", "node": c.key(path), "path": path, "line": 1, "side": "old"})
    for old_path, new_path in sorted(c.match.items()):
        node = c.base.nodes[old_path]
        if node["kind"] == "file" and old_path != new_path and node["lang"] and not is_test(old_path) and old_path not in c.head.nodes:
            names = [name for name, found in public(old_path).items() if not found]
            if names:
                items.append({"text": f"{short(old_path)}의 이름 {len(names)}개 → {new_path}", "node": new_path, "path": old_path, "line": 1, "side": "old"})
    return finding("gone-name", "note", "예전 경로로 더는 쓸 수 없는 공개 이름", "이 저장소 밖에서 import하고 있다면 함께 고쳐야 합니다.", items)


def mutual_dependencies(edges):
    """Two components that need each other now, and did not before."""
    links = {(e["source"], e["target"]): e for e in edges if not e["test"]}
    items = []
    for (x, y), e in sorted(links.items()):
        back = links.get((y, x))
        if x < y and back and e["head"] and back["head"] and not (e["base"] and back["base"]):
            newer = e if e["status"] == "added" else back
            items.append({"text": f"{_part(x)} ⇄ {_part(y)}", "edge": [newer["source"], newer["target"]]})
    return finding("mutual-dependency", "note", "서로 의존하게 된 컴포넌트", "한쪽만 따로 고치거나 떼어 내기 어려워집니다.", items)


def new_dependencies(edges, kept):
    items = [_dependency(e) for e in edges if e["status"] == "added" and not e["test"] and {e["source"], e["target"]} <= kept]
    return finding("new-dependency", "note", "원래 있던 컴포넌트 사이에 새로 생긴 의존", "이전에는 직접 쓰지 않던 컴포넌트입니다.", items)


def lost_dependencies(edges, kept):
    items = [_dependency(e) for e in edges if e["status"] == "removed" and not e["test"] and {e["source"], e["target"]} <= kept]
    return finding("lost-dependency", "note", "원래 있던 컴포넌트 사이에서 없어진 의존", "이제 직접 쓰지 않는 컴포넌트입니다.", items)


def _part(id_):
    return id_ or "(최상위)"


def _dependency(e):
    text = f"{_part(e['source'])} → {_part(e['target'])}"
    return {"text": text + (" (파일이 옮겨져서)" if e.get("moved") else ""), "edge": [e["source"], e["target"]]}


def changed_bases(c):
    items = []
    for id_, n in sorted(c.nodes.items()):
        old, new = n["old"], n["new"]
        if old and new and old["kind"] == "class" and "bases" in n["changes"] and not is_test(new["path"]):
            a, b = _base_names(c.base, old), _base_names(c.head, new)
            if len(a) + len(b) > 6:                      # a long list says less than what is new and what is gone
                text = ", ".join([*(f"+{x}" for x in b if x not in a), *(f"-{x}" for x in a if x not in b)]) or "순서가 바뀜"
            else:
                text = f"{', '.join(a) or '없음'} → {', '.join(b) or '없음'}"
            items.append({"text": f"{new['name']}: {text}", "node": id_, "path": new["path"], "line": new["line"], "side": "new"})
    return finding("changed-base", "note", "상위 타입이 바뀐 타입", "물려받거나 구현하는 것이 달라집니다.", items)


def _base_names(s, node):
    return [t for p, i in node["_def"] for t in s.facts[p].defs[i].base_text]


def wide_changes(c):
    """Changed functions that many other places call."""
    ranked = Counter()
    for id_, n in c.nodes.items():
        new = n["new"]
        if n["old"] and new and new["kind"] in ("function", "method") and {"signature", "body"} & set(n["changes"]) and not is_test(new["path"]):
            who = {a for a, _ in callers_of(c.head, id_) if not is_test(a)}
            if len(who) >= 5:
                ranked[id_] = len(who)
    items = []
    for id_, k in sorted(ranked.items(), key=lambda kv: (-kv[1], kv[0]))[:10]:
        node = c.head.nodes[id_]
        items.append({"text": f"{short(id_)}: 부르는 곳 {k}곳", "node": id_, "path": node["path"], "line": node["line"], "side": "new"})
    return finding("wide-change", "note", "여러 곳에서 부르는 함수의 변경", "영향 범위가 넓습니다.", items)
