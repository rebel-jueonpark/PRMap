"""The comparison as a short text: for a comment on the pull request, or as input for an LLM."""
from __future__ import annotations

from .headline import class_noun, label

WORD = {"added": "추가", "removed": "삭제", "modified": "변경", "moved": "이동"}
CHANGE = {"moved": "다른 곳으로 옮김", "renamed": "이름 변경", "signature": "시그니처 변경", "bases": "상위 타입 변경", "marks": "데코레이터·수식어 변경", "body": "내용 변경"}
MAX_EDGES = 30


def markdown(d: dict, items: int = 6, symbols: int = 60) -> str:
    out = [f"### 구조 비교: {plain(d['title'])}", ""]
    out += [f"- {line}" for line in d["headline"]]
    chart = mermaid(d)
    if chart:
        out += ["", *chart]
    for level, name in (("check", "먼저 확인할 점"), ("note", "참고할 점")):
        found = [f for f in d["findings"] if f["level"] == level]
        if found:
            out += ["", f"**{name}**", ""]
            for f in found:
                out.append(f"- {f['title']} ({f['count']})")
                out += [f"  - {_code(i['text'])}{_link(d, i)}" for i in f["items"][:items]]
                if f["count"] > items:
                    out.append(f"  - 외 {f['count'] - items}개")
    rows = _symbols(d)
    if rows:
        noun = class_noun(s.get("form", "") for s in rows if s["kind"] == "class")
        out += ["", f"<details><summary>구조가 바뀐 {noun + '과' if noun == '타입' else noun + '와'} 함수</summary>", ""]
        files, shown = {}, 0
        for s in rows:
            files.setdefault(s["file"], []).append(s)
        for file, inside in sorted(files.items()):
            limit = 12 if len({s["status"] for s in inside}) == 1 and inside[0]["status"] in ("added", "removed") else 30
            some = inside[:min(limit, symbols - shown)]
            if some:
                out += [f"- `{file}`", *(f"  - {_symbol(s)}" for s in some)]
                if len(some) < len(inside):
                    out.append(f"  - 외 {len(inside) - len(some)}개")
                shown += len(inside)
        if shown < len(rows):
            out.append(f"- 다른 파일에 {len(rows) - shown}개 더 있음")
        out += ["", "</details>"]
    partly = [f["path"] for f in d["other_files"] if f.get("partly")]
    if len(d["other_files"]) > len(partly):
        out += ["", f"구조를 읽지 않는 변경 파일 {len(d['other_files']) - len(partly)}개는 비교에서 빠졌습니다."]
    if partly:
        out += ["", f"일부 문법을 읽지 못한 파일이 {len(partly)}개 있어, 거기서는 빠진 것이 있을 수 있습니다: " + ", ".join(f"`{p}`" for p in partly[:5]) + (f" 외 {len(partly) - 5}개" if len(partly) > 5 else "")]
    return "\n".join(out) + "\n"


def mermaid(d: dict) -> list[str]:
    """Only the dependencies that changed, between the components they join."""
    edges = [e for e in d["component_edges"] if e["status"] != "same" and not e["test"]]
    edges.sort(key=lambda e: (e["status"] == "changed", -(e.get("plus", 0) + e.get("minus", 0))))
    edges = edges[:MAX_EDGES]
    if not edges:
        return []
    parts = {p["id"]: p for p in d["components"]}
    ids, lines, styles = {}, [], []
    for id_ in sorted({x for e in edges for x in (e["source"], e["target"])}):
        ids[id_] = f"c{len(ids)}"
        kind = parts[id_]["status"]
        lines.append(f'  {ids[id_]}["{_quoted(label(id_))}"]' + (f":::{kind}" if kind in ("added", "removed", "modified") else ""))
    for i, e in enumerate(edges):
        text = " ".join(t for t in (f"+{e['plus']}" if e.get("plus") else "", f"-{e['minus']}" if e.get("minus") else "") if t)
        arrow = "-.->" if e["status"] == "removed" else "==>" if e["status"] == "added" else "-->"
        lines.append(f"  {ids[e['source']]} {arrow}{f'|{text}|' if text else ''} {ids[e['target']]}")
        styles.append(f"  linkStyle {i} stroke:{ {'added': '#00a888', 'removed': '#e76624'}.get(e['status'], '#338ced')}")
    return [
        "```mermaid", "flowchart LR", *lines, *styles,
        "  classDef added stroke:#00a888,stroke-width:3px", "  classDef removed stroke:#e76624,stroke-width:3px,stroke-dasharray:6 4", "  classDef modified stroke:#338ced,stroke-width:2px",
        "```", "", "굵은 선은 새로 생긴 의존, 점선은 없어진 의존입니다. 화살표는 쓰는 쪽에서 쓰이는 쪽으로 향합니다.",
    ]


def _symbols(d):
    return [s for s in d["symbols"] if not s["test"] and s["kind"] != "file" and s["status"] != "same" and s.get("structural")]


def _symbol(s) -> str:
    name = s["id"].split("::", 1)[-1].removesuffix(" (이전)").replace("`", "'")
    old, new = s.get("old"), s.get("new")
    what = WORD[s["status"]] if s["status"] in ("added", "removed") else ", ".join(CHANGE[c] for c in s["changes"])
    line = f"`{name}` {what}"
    changes = s.get("changes", ())
    was = [f"이전 이름 `{s['old_name']}`"] if "old_name" in s else []
    if old and new and old["path"] != new["path"]:
        was.append(f"이전 위치 `{old['path']}`")
    if was:
        line += f" ({', '.join(was)})"
    if "bases" in changes and old["signature"] == new["signature"]:
        a, b = old.get("bases", []), new.get("bases", [])
        line += ": " + ", ".join([*(f"+{_code(x)}" for x in b if x not in a), *(f"-{_code(x)}" for x in a if x not in b)])
    elif "signature" in changes or "bases" in changes:
        a, b = old.get("variants", [old["signature"]]), new.get("variants", [new["signature"]])
        gone, come = [_code(x) for x in a if x not in b], [_code(x) for x in b if x not in a]     # one name can have several
        line += f": {', '.join(gone)} → {', '.join(come)}" if gone and come else ": " + ", ".join([*(f"+{x}" for x in come), *(f"-{x}" for x in gone)])
    return line


def _link(d, item) -> str:
    if not item.get("path"):
        return ""
    where = f"{item['path'].rsplit('/', 1)[-1]}:{item['line']}"
    if not d["web"]:
        return f" ({where})"
    commit = d["base" if item.get("side") == "old" else "head"]["commit"]
    return f" ([{where}]({d['web']}/blob/{commit}/{item['path'].replace(' ', '%20')}#L{item['line']}))"


def _code(text: str) -> str:
    return "`" + text.replace("`", "'") + "`"


def _quoted(text: str) -> str:
    return text.replace("&", "#amp;").replace('"', "#quot;").replace("<", "#lt;").replace(">", "#gt;")


def plain(text: str) -> str:
    """A title from outside must not turn into markup, mentions or images."""
    for mark in "\\`*_[]<>|!#":
        text = text.replace(mark, "\\" + mark)
    return text.replace("@", "@\u200b")
