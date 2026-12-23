"""What the adapters share: walking a syntax tree with scopes, hashing code, reading comments.

An adapter captures the interesting nodes with one query. They are visited in source order, each
by the method named after its tag, together with the definition they stand in. A method that opens
a definition returns its index.
"""
from __future__ import annotations

import re
from collections import defaultdict

from tree_sitter import Parser, Query, QueryCursor

from ..facts import Def, Facts, digest, first_paragraph, normal, one_line

NOT_DOC = re.compile(r"^(@|eslint|ts-|prettier|istanbul|nolint|clang-format|go:|\+build|region|endregion|#|={3,}|-{3,}|\*{3,}|/{3,}|TODO|FIXME)")
LEGAL = re.compile(r"copyright|licen[sc]e|spdx|all rights reserved", re.I)
OPENING = re.compile(rb"(\s*(\{|=>|=|;))+\s*$")       # what stands between a head and its body
MARGIN = re.compile(r"^[\s/*!<]+|[\s*/]+$")


class Reader:
    LANG = ""
    ORDER: dict[str, int] = {}                     # which tag goes first when nodes start at the same place
    SEALED = ("function", "method")                # kinds whose inner functions belong to them

    def __init__(self, path: str, src: bytes, keep: bool = False):
        self.src, self.keep = src, keep
        self.f = Facts(path, self.LANG, loc=src.count(b"\n") + (not src.endswith(b"\n") and bool(src)))
        self.names: dict[bytes, str] = {}
        self.bodies: list[list[tuple[int, int]]] = []  # the code of each definition, which may stand in several places
        self.cuts: dict[int, list] = defaultdict(list) # what does not count as code of a definition: the ones inside it
        self.calls: dict[tuple, list[int]] = {}
        self.skip_to = 0                               # leaves out everything before this byte
        self.seen: set[int] = set()                    # functions that are definitions, not lambdas

    # -- text ----------------------------------------------------------------------------------
    def text(self, node) -> str:
        raw = self.src[node.start_byte:node.end_byte]
        known = self.names.get(raw)
        if known is None:
            known = self.names[raw] = raw.decode("utf-8", "replace")
        return known

    def without(self, start, end, cuts):
        """The code in a range, minus comments and minus some parts."""
        out, at = bytearray(), start
        for a, b in sorted(cuts):
            if a >= end:
                break
            if a > at:
                out += self.clean[at:a] + b" "
            at = max(at, b)
        return bytes(out + self.clean[at:end])

    def doc_before(self, node) -> str:
        """The first line of the comment right above a node."""
        found, line, prev = [], node.start_point[0], node.prev_sibling
        while prev is not None and "comment" in prev.type and prev.end_point[0] - (prev.end_point[1] == 0) >= line - 1:
            found.append(prev)
            line, prev = prev.start_point[0], prev.prev_sibling
        return self.first_line("\n".join(self.text(c) for c in reversed(found))) if found else ""

    @staticmethod
    def first_line(text) -> str:
        lines = [MARGIN.sub("", line).strip() for line in text.splitlines()]
        return first_paragraph([line for line in lines if not NOT_DOC.match(line)])

    def file_doc(self, root) -> str:
        text = ""
        for child in root.children[:8]:
            if "comment" not in child.type:
                break
            words = self.text(child)
            if not LEGAL.search(words):
                text += words + "\n"
        return self.first_line(text)

    # -- walking -------------------------------------------------------------------------------
    def read(self, parser: Parser, query: Query) -> Facts:
        f, src = self.f, self.src
        root = self.syntax_tree(parser)
        f.error = f.error or root.has_error
        found = QueryCursor(query).captures(root)
        clean = bytearray(src)
        for c in found.pop("comment", ()):
            clean[c.start_byte:c.end_byte] = b" " * (c.end_byte - c.start_byte)
        self.clean = clean
        f.doc = self.file_doc(root)
        order = self.ORDER
        items = sorted(((n.start_byte, order.get(tag, 5), -n.end_byte, tag, n) for tag, nodes in found.items() for n in nodes), key=lambda item: item[:3])
        visit = {tag: getattr(self, f"on_{tag}") for tag in found}
        self.start(root)
        stack: list[tuple[int, int]] = []
        for start, _, _, tag, node in items:
            while stack and stack[-1][0] <= start:
                stack.pop()
            if start < self.skip_to:
                continue
            index = visit[tag](node, stack[-1][1] if stack else -1)
            if index is not None:
                stack.append((node.end_byte, index))
        self.finish(root)
        f.calls = [(scope, callee, tuple(lines[:20])) for (scope, callee), lines in self.calls.items()]
        for i, d in enumerate(f.defs):
            code = b" ".join(self.without(*part, self.cuts[i]) for part in self.bodies[i])
            d.size = len(code.split())
            if self.keep:                                    # only files that differ are compared
                d.code = code.decode("utf-8", "replace")
                d.body = digest(normal(d.code))
        if self.keep:
            f.body = digest(normal(self.without(0, len(src), self.cuts[-1]).decode("utf-8", "replace")))
        return f

    def syntax_tree(self, parser: Parser):
        """The syntax tree. Its positions are those in the code."""
        return parser.parse(self.src).root_node

    def start(self, root):
        """Before the first node."""

    def finish(self, root):
        """After the last node."""

    # -- facts ---------------------------------------------------------------------------------
    def sealed(self, scope) -> bool:
        return scope >= 0 and self.f.defs[scope].kind in self.SEALED

    def define(self, node, name, kind, scope, *, outer=None, body=None, head_end=None, marks=(), form="", sig=None, within=None) -> int:
        """Adds a definition. `outer` also covers decorators and export; `body` is its code.

        `within` is the definition whose code it stands in, when that is not the one it belongs to.
        """
        outer = outer or node
        if sig is None:
            head = bytes(self.clean[node.start_byte: head_end or (body.start_byte if body else node.end_byte)])
            sig = one_line(OPENING.sub(b"", head))
        end = outer.end_point[0] + (outer.end_point[1] > 0)
        d = Def(name, kind, scope, node.start_point[0] + 1, end, sig, self.doc_before(outer), marks=tuple(marks), form=form)
        index = len(self.f.defs)
        self.f.defs.append(d)
        self.bodies.append([(body.start_byte, body.end_byte)] if body else [])
        self.cuts[scope if within is None else within].append((outer.start_byte, outer.end_byte))
        return index

    def call(self, node, scope, callee):
        if callee is not None:
            self.calls.setdefault((scope, callee), []).append(node.start_point[0] + 1)

    def set(self, scope, name, kind, expr):
        """Says what a local name stands for."""
        self.f.binds.setdefault((scope, name), []).append((kind, expr) if expr or kind in "sS" else ("?", None))

    def attribute(self, cls, name, kind, expr, scope):
        """Says what a field of a class holds, as far as it is known."""
        known = self.f.attrs.setdefault((cls, name), [])
        if expr:
            known.append((kind, expr, scope))

    def class_of(self, scope) -> int | None:
        defs = self.f.defs
        while scope >= 0:
            if defs[scope].kind == "class":
                return scope
            scope = defs[scope].parent
        return None


def either(options):
    """Any one of several expressions."""
    found = []
    for option in options:
        if option:
            found.extend(option[1] if option[0] == "o" else (option,))
    return ("o", tuple(found)) if len(found) > 1 else (found[0] if found else None)


def path_of(parts):
    """a.b.c as an expression."""
    expr = ("n", parts[0])
    for part in parts[1:]:
        expr = ("a", expr, part)
    return expr
