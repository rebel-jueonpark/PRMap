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


def dangling_imports(c):
    before = {(c.match.get(m["path"], m["path"]), m["module"], m["name"]) for m in c.base.missing}
    generated = {m["module"] for m in c.base.missing if m["name"] is None} | {m["module"] for m in c.base.missing}
    items = []
    for m in c.head.missing:
        key = (m["path"], m["module"], m["name"])
        if key not in before and not (m["path"] not in c.back and m["module"] in generated):
            what = f"{m['module']}.{m['name']}" if m["name"] else m["module"]
            items.append({"text": what, "node": m["path"], "path": m["path"], "line": m["line"], "side": "new"})
    return finding("dangling-import", "check", "없는 이름을 import함", "PR 이후 코드에서 이 이름을 찾을 수 없습니다. 빌드할 때 만들어지는 모듈이면 괜찮습니다.", items)


def dangling_calls(c):
    items = []
    for (kind, a, b), e in c.edges.items():
        if kind != "call" or e["status"] != "removed" or a not in c.head.nodes or b in c.head.nodes:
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
        if not old or not new or new["kind"] != "method" or "signature" not in n["changes"] or new["name"].startswith("__"):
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


def new_cycles(c):
    """Files that import each other now and did not before. Type-only and in-function imports do not count."""
    def graph(s):
        out = defaultdict(set)
        for (kind, a, b), e in s.edges.items():
            if kind == "import" and not e.get("typing") and not e.get("lazy"):
                out[a].add(b)
        return out

    now, before, items, seen = graph(c.head), None, [], set()
    for (kind, a, b), e in sorted(c.edges.items()):
        if kind != "import" or e["status"] != "added" or e["new"].get("typing") or e["new"].get("lazy"):
            continue
        back = _path(now, b, a)
        if not back:
            continue
        loop = frozenset(back)
        if loop in seen:
            continue
        before = before or graph(c.base)
        olds = [c.back.get(x) for x in back]
        if all(olds) and _path(before, olds[0], olds[-1]) and _path(before, olds[-1], olds[0]):
            continue                                     # they already depended on each other
        seen.add(loop)
        items.append({"text": " → ".join(short(x) for x in [a, *back]), "node": a, "path": a, "line": e["new"]["lines"][0], "side": "new", "nodes": back})
    return finding("cycle", "check", "새로 생긴 순환 import", "서로를 import하게 되어 불러오는 순서에 따라 오류가 날 수 있습니다.", items)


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
            where = sorted(files)[0]
            items.append({"text": f"{name} (파일 {len(files)}개)", "node": where, "path": where, "line": 1, "side": "new"})
    return finding("new-package", "check", "처음 쓰는 외부 패키지", "이 저장소의 다른 곳에서는 쓰지 않던 패키지입니다.", items)


def gone_names(c):
    """Public names that are no longer where other repositories would import them from."""
    items = []
    for id_, n in sorted(c.nodes.items()):
        old, new = n["old"], n["new"]
        if not old or old["kind"] not in ("class", "function") or is_test(old["path"]) or old["parent"] != old["path"] or not old["lang"]:
            continue
        if old["name"].startswith("_") or "/." in "/" + old["path"]:
            continue
        if new and new["path"] == old["path"] and new["name"] == old["name"]:
            continue
        if new is None or "moved" in n["changes"] or "renamed" in n["changes"]:
            if old["path"] in c.head.facts and c.head.linker.module_name(old["path"], old["name"]):
                continue                                 # the old address still works
            where = f" → {new['path']}" if new and new["path"] != old["path"] else f" → {new['name']}" if new else " (삭제)"
            items.append({"text": f"{old['name']}{where}", "node": id_, "path": old["path"], "line": old["line"], "side": "old"})
    for old_path, new_path in sorted(c.match.items()):
        node = c.base.nodes[old_path]
        if node["kind"] == "file" and old_path != new_path and node["lang"] and not is_test(old_path) and old_path not in c.head.nodes:
            names = [k for k in c.base.linker.top.get(old_path, ()) if not k.startswith("_")]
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
            items.append({"text": f"{new['name']}: {', '.join(a) or '없음'} → {', '.join(b) or '없음'}", "node": id_, "path": new["path"], "line": new["line"], "side": "new"})
    return finding("changed-base", "note", "상위 클래스가 바뀐 클래스", "물려받는 메서드와 속성이 달라집니다.", items)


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
