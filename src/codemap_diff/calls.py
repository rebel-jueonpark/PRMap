"""Checks whether existing calls still fit a Python function whose parameters changed."""
from __future__ import annotations

from .facts import Param


def problem(params: list[Param], positional: int, keywords: list[str], bound: bool) -> str | None:
    """Why a call does not fit, or None. `bound` leaves out self or cls."""
    if bound and params and params[0].kind in ("pos", "posonly"):
        params = params[1:]
    slots = [p for p in params if p.kind in ("pos", "posonly")]
    takes_more = any(p.kind == "*" for p in params)
    takes_any = any(p.kind == "**" for p in params)
    if positional > len(slots) and not takes_more:
        return f"위치 인자를 {len(slots)}개까지 받는데 {positional}개를 넘김"
    filled = {p.name for p in slots[:positional]}
    names = {p.name for p in params if p.kind in ("pos", "kw")}
    for k in keywords:
        if k in filled:
            return f"인자 {k}이(가) 두 번 들어감"
        if k not in names and not takes_any:
            return f"없는 인자 {k}을(를) 넘김"
    for p in params:
        if p.kind in ("pos", "posonly", "kw") and not p.default and p.name not in filled and p.name not in keywords:
            return f"필수 인자 {p.name}이(가) 빠짐"
    return None


def fits(params: list[Param], positional: int, keywords: list[str], method: bool) -> str | None:
    """Why a call does not fit. A method may also be called through its class, with the object passed in."""
    why = problem(params, positional, keywords, method)
    if why and method and not problem(params, positional, keywords, False):
        return None
    return why


def calls_on(src: bytes, name: str, lines: list[int]):
    """(line, positional count, keywords) of the Python calls of `name` on these lines.

    Calls that unpack *args or **kwargs are left out: what they pass is not known.
    """
    from .lang import python

    wanted, out = set(lines), []
    todo = [python.PARSER.parse(src).root_node]
    first, last = min(wanted) - 1, max(wanted) - 1
    while todo:
        node = todo.pop()
        if node.end_point[0] < first or node.start_point[0] > last:
            continue
        if node.type == "call" and node.start_point[0] + 1 in wanted:
            fn, args = node.child_by_field_name("function"), node.child_by_field_name("arguments")
            tail = fn.child_by_field_name("attribute") if fn and fn.type == "attribute" else fn
            if tail is not None and args is not None and src[tail.start_byte:tail.end_byte].decode("utf-8", "replace") == name:
                if args.type == "argument_list":
                    given = [c for c in args.named_children if c.type != "comment"]
                    if not any(c.type in ("list_splat", "dictionary_splat") for c in given):
                        keywords = [c.child_by_field_name("name") for c in given if c.type == "keyword_argument"]
                        names = [src[k.start_byte:k.end_byte].decode("utf-8", "replace") for k in keywords if k]
                        out.append((node.start_point[0] + 1, len(given) - len(keywords), names))
        todo.extend(node.children)
    return sorted(out)
