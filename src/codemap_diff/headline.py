"""Says in a few sentences what a change did to the structure. Worked out from the data, not generated."""
from __future__ import annotations


def headline(d: dict) -> list[str]:
    """Each sentence is plain text; names stand between backquotes."""
    out = []
    code = d["summary"]["code"]
    parts = [p for p in d["components"] if not p["test"]]
    fresh, gone = [p["id"] for p in parts if p["status"] == "added"], [p["id"] for p in parts if p["status"] == "removed"]
    if fresh:
        out.append(f"새 컴포넌트 {len(fresh)}개: {names(fresh)}")
    if gone:
        out.append(f"없어진 컴포넌트 {len(gone)}개: {names(gone)}")
    known = {p["id"] for p in parts} - set(fresh) - set(gone)
    links = [e for e in d["component_edges"] if not e["test"] and e["source"] in known and e["target"] in known]
    plus, minus = [e for e in links if e["status"] == "added"], [e for e in links if e["status"] == "removed"]
    if plus or minus:
        what = [f"{len(x)}개 {verb}" for x, verb in ((plus, "추가"), (minus, "삭제")) if x]
        first = plus[0] if plus else minus[0]
        out.append(f"원래 있던 컴포넌트 사이의 의존 {', '.join(what)} (예: `{label(first['source'])}` → `{label(first['target'])}`)")

    pieces, types = [], class_noun(s.get("form", "") for s in d["symbols"] if s["kind"] == "class" and not s["test"] and s["status"] != "same")
    for level, noun in (("file", "파일"), ("class", types), ("function", "함수")):
        n = code.get(level, {})
        words = [f"{n[k]}개 {verb}" for k, verb in (("added", "추가"), ("removed", "삭제"), ("moved", "이동"), ("renamed", "이름 변경")) if n.get(k)]
        if words:
            pieces.append(f"{noun} {', '.join(words)}")
    if pieces:
        out.append("; ".join(pieces))
    changed = [s for s in d["symbols"] if not s["test"] and s["status"] in ("modified", "moved") and "signature" in s.get("changes", ())]
    if changed:
        functions = [s for s in changed if s["kind"] != "class"]
        callers = {a for s in functions for a, _line in s.get("callers", ())}
        words = [f"{noun} {n}개" for noun, n in (("함수", len(functions)), (types, len(changed) - len(functions))) if n]
        out.append(f"시그니처가 바뀐 {', '.join(words)}" + (f"; 바뀐 함수를 부르는 곳 {len(callers)}곳" if callers else ""))
    if not out:
        n = code.get("function", {}).get("body", 0) + code.get("class", {}).get("body", 0)
        if n:
            out.append(f"구조는 그대로이고 함수와 {types} {n}개의 내용만 바뀌었습니다")
        elif code.get("file"):
            out.append("구조는 그대로이고 파일 안의 다른 코드만 바뀌었습니다")
        elif d["summary"]["test"].get("file"):
            out.append("테스트만 바뀌었습니다")
        else:
            out.append("구조를 읽을 수 있는 파일은 바뀌지 않았습니다")
    return out


def class_noun(forms) -> str:
    """Go and Rust have no classes; there, and where languages meet, the word is type."""
    return "타입" if set(forms) - {"", "class"} else "클래스"


def label(id_: str) -> str:
    return id_ or "(최상위)"


def names(ids: list[str], limit: int = 3) -> str:
    text = ", ".join(f"`{label(i)}`" for i in ids[:limit])
    return text + (f" 외 {len(ids) - limit}개" if len(ids) > limit else "")
