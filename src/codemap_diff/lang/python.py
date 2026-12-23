"""Python adapter."""
from __future__ import annotations

import re

import tree_sitter_python
from tree_sitter import Language, Parser, Query, QueryCursor

from ..facts import Def, Facts, Import, Param, digest, first_paragraph, normal, one_line

LANGUAGE = Language(tree_sitter_python.language())
PARSER = Parser(LANGUAGE)
QUERY = Query(
    LANGUAGE,
    """
    (class_definition) @def
    (function_definition) @def
    (import_statement) @import
    (import_from_statement) @from
    (call) @call
    (assignment) @assign
    (named_expression) @walrus
    (for_statement) @for
    (for_in_clause) @for
    (as_pattern) @as
    (lambda_parameters) @lambda
    (if_statement) @if
    (comment) @comment
    """,
)
DOTTED = re.compile(r"[A-Za-z_][\w.]*\Z")
# Wrappers whose first argument is the type that matters.
COPIES = {"list", "tuple", "set", "frozenset", "sorted", "reversed", "iter"}
UNWRAP = {"Optional", "Final", "ClassVar", "Annotated", "Required", "NotRequired", "ReadOnly", "Awaitable"}


def parse(path: str, src: bytes, keep: bool = False) -> Facts:
    return _Reader(path, src, keep).run()


class _Reader:
    def __init__(self, path: str, src: bytes, keep: bool):
        self.src, self.keep = src, keep
        self.f = Facts(path, "python", loc=src.count(b"\n") + (not src.endswith(b"\n") and bool(src)))
        self.names: dict[bytes, str] = {}

    # -- text -----------------------------------------------------------------
    def text(self, node) -> str:
        raw = self.src[node.start_byte:node.end_byte]
        known = self.names.get(raw)
        if known is None:
            known = self.names[raw] = raw.decode("utf-8", "replace")
        return known

    # -- expressions ----------------------------------------------------------
    def ex(self, node):
        kind = node.type
        if kind == "identifier":
            return ("n", self.text(node))
        if kind == "attribute":
            attr = node.child_by_field_name("attribute")
            return ("a", self.ex(node.child_by_field_name("object")), self.text(attr)) if attr else None
        if kind == "call":
            fn = node.child_by_field_name("function")
            callee = self.ex(fn) if fn else None
            if callee is None:
                return None
            if callee[-1] == "cast" and callee[0] in "na":
                args = node.child_by_field_name("arguments")
                first = args.named_children[0] if args and args.named_child_count else None
                return ("t", self.tx(first)) if first else None
            if callee[0] == "n" and callee[1] in COPIES:                    # list(xs) holds what xs holds
                args = node.child_by_field_name("arguments")
                same = self.ex(args.named_children[0]) if args and args.named_child_count else None
                return same or ("c", callee)
            return ("c", callee)
        if kind == "subscript":
            value, index = self.ex(node.child_by_field_name("value")), node.child_by_field_name("subscript")
            if index is not None and index.type == "slice":
                return value
            return ("i", value) if value else None
        if kind in ("await", "parenthesized_expression"):
            for child in node.named_children:
                if child.type != "comment":
                    return self.ex(child)
            return None
        if kind == "boolean_operator":
            return self.either(node.child_by_field_name("left"), node.child_by_field_name("right"))
        if kind == "conditional_expression":
            kids = [c for c in node.named_children if c.type != "comment"]
            return self.either(kids[0], kids[-1]) if len(kids) == 3 else None
        if kind == "named_expression":
            return self.ex(node.child_by_field_name("value"))
        if kind in ("list_comprehension", "generator_expression", "set_comprehension"):
            body = self.ex(node.child_by_field_name("body"))
            return ("l", body) if body else None
        if kind in ("list", "tuple", "set"):
            for child in node.named_children:
                item = self.ex(child)
                if item:
                    return ("l", item)
        return None

    def either(self, *nodes):
        found = tuple(e for e in (self.ex(n) for n in nodes if n) if e)
        return ("o", found) if len(found) > 1 else (found[0] if found else None)

    def tx(self, node):
        """A type annotation."""
        kind = node.type
        if kind == "type":
            return self.tx(node.named_children[0]) if node.named_child_count else None
        if kind in ("identifier", "attribute"):
            return self.ex(node)
        if kind in ("generic_type", "subscript"):
            if kind == "subscript":
                base = self.ex(node.child_by_field_name("value"))
                args = [self.tx(c) for c in node.children_by_field_name("subscript")]
            else:
                kids = node.named_children
                base = self.ex(kids[0]) if kids else None
                params = next((k for k in kids if k.type == "type_parameter"), None)
                args = [self.tx(c) for c in params.named_children] if params else []
            if base is None:
                return None
            if base[-1] in UNWRAP:
                return args[0] if args else None
            if base[-1] == "Union":
                return self.union(args)
            return ("g", base, tuple(args))
        if kind == "union_type":
            return self.union([self.tx(c) for c in node.named_children])
        if kind == "binary_operator":
            return self.union([self.tx(node.child_by_field_name("left")), self.tx(node.child_by_field_name("right"))])
        if kind == "string":
            body = "".join(self.text(c) for c in node.named_children if c.type == "string_content").strip()
            if DOTTED.match(body):
                return dotted(body)
            if body and "\n" not in body:
                tree = PARSER.parse(b"x: " + body.encode())
                hint = tree.root_node.named_children
                sub = _Reader.__new__(_Reader)
                sub.src, sub.names = b"x: " + body.encode(), {}
                if hint and hint[0].type == "expression_statement" and hint[0].named_child_count:
                    typed = hint[0].named_children[0].child_by_field_name("type")
                    return sub.tx(typed) if typed else None
        return None

    @staticmethod
    def union(options):
        found = []
        for option in options:
            if option:
                found.extend(option[1] if option[0] == "o" else (option,))
        return ("o", tuple(found)) if len(found) > 1 else (found[0] if found else None)

    # -- the file -------------------------------------------------------------
    def run(self) -> Facts:
        f, src = self.f, self.src
        root = PARSER.parse(src).root_node
        f.error = root.has_error
        found = QueryCursor(QUERY).captures(root)
        comments = found.pop("comment", [])
        clean = bytearray(src)
        for c in comments:
            clean[c.start_byte:c.end_byte] = b" " * (c.end_byte - c.start_byte)
        self.clean = clean
        typing_ranges = [
            (n.start_byte, n.child_by_field_name("consequence").end_byte)
            for n in found.pop("if", ())
            if self.text(n.child_by_field_name("condition")).endswith("TYPE_CHECKING") and n.child_by_field_name("consequence")
        ]
        f.doc = self.docstring(root)

        order = {"def": 0, "import": 1, "from": 1, "assign": 2, "walrus": 2, "for": 2, "as": 2, "lambda": 2, "call": 3}
        items = sorted(
            ((n.start_byte, order[tag], -n.end_byte, tag, n) for tag, nodes in found.items() for n in nodes),
            key=lambda item: item[:3],
        )
        stack: list[tuple[int, int]] = []          # (end byte, def index) of the open definitions
        hidden_end = 0                             # inside a class that is local to a function
        calls: dict[tuple, list[int]] = {}
        outside = []                               # byte ranges taken out of the file's own body
        typed_only = []                            # under TYPE_CHECKING, where the other branch says what really runs
        for start, _, _, tag, node in items:
            while stack and stack[-1][0] <= start:
                stack.pop()
            scope = stack[-1][1] if stack else -1
            if tag == "call":
                fn = node.child_by_field_name("function")
                callee = self.ex(fn) if fn else None
                if callee is None:
                    continue
                if start < hidden_end and root_name(callee) == "self":
                    continue
                calls.setdefault((scope, callee), []).append(node.start_point[0] + 1)
            elif tag == "def":
                in_function = scope >= 0 and f.defs[scope].kind != "class"
                if in_function:
                    self.local_def(node, scope)
                    if node.type == "class_definition":
                        hidden_end = max(hidden_end, node.end_byte)
                    continue
                index = self.define(node, scope)
                stack.append((node.end_byte, index))
                if scope == -1:
                    outside.append(self.span(node))
            elif tag == "import" or tag == "from":
                typing = any(a <= start < b for a, b in typing_ranges)
                (self.import_ if tag == "import" else self.from_)(node, scope, typing)
                if scope == -1:
                    outside.append((node.start_byte, node.end_byte))
            elif tag == "assign":
                if any(a <= start < b for a, b in typing_ranges):
                    typed_only.append((node, scope))
                else:
                    self.assign(node, scope)
            elif tag == "walrus":
                self.bind(scope, node.child_by_field_name("name"), "v", self.ex(node.child_by_field_name("value")))
            elif tag == "for":
                left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
                if left and right:
                    self.loop(scope, left, right)
            elif tag == "as":
                target = next((c for c in node.named_children if c.type == "as_pattern_target"), None)
                if target is not None and target.named_child_count:
                    self.bind(scope, target.named_children[0], "v", self.ex(node.named_children[0]))
            elif tag == "lambda":
                for p in node.named_children:
                    if p.type == "identifier":
                        f.binds.setdefault((scope, self.text(p)), []).append(("?", None))
        for node, scope in typed_only:
            self.assign(node, scope)
        f.calls = [(scope, callee, tuple(lines[:20])) for (scope, callee), lines in calls.items()]
        if self.keep:
            f.body = digest(normal("\n" + self.without(0, len(src), outside, doc=root).decode("utf-8", "replace"), True))
        return f

    def span(self, node):
        parent = node.parent
        return (parent.start_byte, parent.end_byte) if parent and parent.type == "decorated_definition" else (node.start_byte, node.end_byte)

    def without(self, start, end, cuts, doc=None):
        """The code in a range, minus some parts, minus its docstring."""
        if doc is not None:
            string = self.doc_node(doc)
            if string is not None:
                cuts = [*cuts, (string.start_byte, string.end_byte)]
        out, at = bytearray(), start
        for a, b in sorted(cuts):
            if a > at:
                out += self.clean[at:a] + b" "
            at = max(at, b)
        return bytes(out + self.clean[at:end])

    @staticmethod
    def doc_node(body):
        for child in body.named_children:
            if child.type == "comment":
                continue
            if child.type == "expression_statement" and child.named_child_count and child.named_children[0].type == "string":
                return child.named_children[0]
            return None
        return None

    def docstring(self, body) -> str:
        node = self.doc_node(body) if body else None
        if node is None:
            return ""
        text = "".join(self.text(c) for c in node.named_children if c.type != "interpolation" and c.type == "string_content")
        return first_paragraph(text.splitlines())

    # -- definitions ----------------------------------------------------------
    def define(self, node, scope) -> int:
        f = self.f
        name = self.text(node.child_by_field_name("name"))
        body = node.child_by_field_name("body")
        is_class = node.type == "class_definition"
        outer = node.parent if node.parent and node.parent.type == "decorated_definition" else None
        marks = tuple(one_line(bytes(self.clean[d.start_byte:d.end_byte]), 200) for d in outer.named_children if d.type == "decorator") if outer else ()
        head_end = body.start_byte if body else node.end_byte
        head = bytes(self.clean[node.start_byte:head_end]).rstrip().rstrip(b":")
        d = Def(
            name, "class" if is_class else ("method" if scope >= 0 else "function"), scope,
            node.start_point[0] + 1, node.end_point[0] + 1, one_line(head), self.docstring(body), marks=marks,
        )
        index = len(f.defs)
        f.defs.append(d)
        if is_class:
            supers = node.child_by_field_name("superclasses")
            for s in supers.named_children if supers else ():
                if s.type in ("identifier", "attribute", "subscript", "call"):
                    expr = self.tx(s) if s.type != "call" else self.ex(s)
                    if expr:
                        d.bases.append(expr)
                        d.base_text.append(one_line(self.src[s.start_byte:s.end_byte], 200))
            cuts = [self.span(c.child_by_field_name("definition") or c) if c.type == "decorated_definition" else (c.start_byte, c.end_byte)
                    for c in self.inner_defs(body)] if body else []
            code = self.without(body.start_byte, node.end_byte, cuts, doc=body) if body else b""
        else:
            self.params(node, d, index, marks, scope)
            returns = node.child_by_field_name("return_type")
            d.returns = self.tx(returns) if returns else None
            code = self.without(body.start_byte, node.end_byte, [], doc=body) if body else b""
        d.size = len(code.split())
        if self.keep:                                        # only files that differ are compared
            d.code = code.decode("utf-8", "replace")
            d.body = digest(normal("\n" + " " * (body.start_point[1] if body else 0) + d.code, True))
        return index

    def inner_defs(self, body):
        """Definitions directly in a class body, including those under an `if` or `try`."""
        todo = list(body.named_children)
        while todo:
            n = todo.pop()
            if n.type in ("function_definition", "class_definition", "decorated_definition"):
                yield n
            elif n.type in ("if_statement", "try_statement", "with_statement", "block", "else_clause", "elif_clause", "except_clause", "finally_clause"):
                todo.extend(n.named_children)

    def params(self, node, d, index, marks, scope):
        params, kind = [], "pos"
        for p in node.child_by_field_name("parameters").named_children:
            t = p.type
            name, default, hint = None, False, None
            if t == "comment":
                continue
            if t == "positional_separator":
                for q in params:
                    q.kind = "posonly" if q.kind == "pos" else q.kind
                continue
            if t == "keyword_separator":
                kind = "kw"
                continue
            target = p
            if t in ("typed_parameter", "typed_default_parameter", "default_parameter"):
                hint = p.child_by_field_name("type")
                default = t != "typed_parameter"
                target = p.child_by_field_name("name") or p.named_children[0]
            this = kind
            if target.type == "list_splat_pattern":
                this, kind = "*", "kw"
                target = target.named_children[0] if target.named_child_count else target
            elif target.type == "dictionary_splat_pattern":
                this = "**"
                target = target.named_children[0] if target.named_child_count else target
            if target.type != "identifier":
                continue
            name = self.text(target)
            params.append(Param(name, this, default, one_line(self.src[hint.start_byte:hint.end_byte], 200) if hint else ""))
            typed = self.tx(hint) if hint else None
            if len(params) == 1 and scope >= 0 and this == "pos" and not any("staticmethod" in m for m in marks):
                is_cls = any("classmethod" in m for m in marks) or name in ("cls", "mcs") or d.name in ("__new__", "__init_subclass__", "__class_getitem__")
                self.f.binds.setdefault((index, name), []).append(("S" if is_cls else "s", None))
            elif this in ("*", "**"):
                self.f.binds.setdefault((index, name), []).append(("t", ("g", ("n", "list"), (typed,))) if typed else ("?", None))
            else:
                self.f.binds.setdefault((index, name), []).append(("t", typed) if typed else ("?", None))
        d.params = params

    def local_def(self, node, scope):
        """A function or class inside a function: part of that function, but its names hide outer ones."""
        name = node.child_by_field_name("name")
        self.f.binds.setdefault((scope, self.text(name)), []).append(("?", None))
        params = node.child_by_field_name("parameters")
        for p in params.named_children if params else ():
            hint = p.child_by_field_name("type")
            target = p.child_by_field_name("name") or (p.named_children[0] if p.named_child_count else p)
            if target.type == "identifier" and self.text(target) != "self":
                self.f.binds.setdefault((scope, self.text(target)), []).append(("t", self.tx(hint)) if hint else ("?", None))

    # -- bindings -------------------------------------------------------------
    def bind(self, scope, target, kind, expr):
        if target is None:
            return
        f = self.f
        if target.type == "identifier":
            f.binds.setdefault((scope, self.text(target)), []).append((kind, expr) if expr else ("?", None))
        elif target.type == "attribute":
            owner = target.child_by_field_name("object")
            if owner.type == "identifier" and scope >= 0 and f.defs[scope].kind == "method":
                first = f.binds.get((scope, self.text(owner)))
                if first and first[0][0] in "sS" and expr:
                    cls = f.defs[scope].parent
                    f.attrs.setdefault((cls, self.text(target.child_by_field_name("attribute"))), []).append((kind, expr, scope))
        elif target.type in ("pattern_list", "tuple_pattern", "list_pattern"):
            for child in target.named_children:
                self.bind(scope, child, "?", None)

    def assign(self, node, scope):
        left, right, hint = (node.child_by_field_name(k) for k in ("left", "right", "type"))
        if left is None:
            return
        f = self.f
        in_class = scope >= 0 and f.defs[scope].kind == "class"
        typed = self.tx(hint) if hint else None
        value = self.ex(right) if right is not None and right.type != "assignment" else None
        if in_class and left.type == "identifier":
            for kind, expr in (("t", typed), ("v", value)):
                if expr:
                    f.attrs.setdefault((scope, self.text(left)), []).append((kind, expr, scope))
            return
        if left.type == "pattern_list" and right is not None and right.type == "expression_list" and left.named_child_count == right.named_child_count:
            for a, b in zip(left.named_children, right.named_children):
                self.bind(scope, a, "v", self.ex(b))
            return
        if typed:
            self.bind(scope, left, "t", typed)
        if value or not typed:
            self.bind(scope, left, "v", value)

    def loop(self, scope, left, right):
        source = self.ex(right)
        if left.type == "identifier":
            self.bind(scope, left, "e", source)
            return
        kids = left.named_children
        if source and source[0] == "c" and right.type == "call":
            fn = source[1]
            args = right.child_by_field_name("arguments")
            first = args.named_children[0] if args and args.named_child_count else None
            if fn == ("n", "zip") and first and len(kids) <= args.named_child_count:        # for a, b in zip(xs, ys)
                for target, given in zip(kids, args.named_children):
                    self.loop_target(scope, target, self.ex(given))
                return
            if fn == ("n", "enumerate") and first and len(kids) == 2:       # for i, x in enumerate(xs)
                self.bind(scope, kids[0], "?", None)
                self.loop_target(scope, kids[1], self.ex(first))
                return
            if fn[0] == "a" and fn[2] == "items" and fn[1] and len(kids) == 2:              # for k, v in d.items()
                self.bind(scope, kids[0], "?", None)
                self.loop_target(scope, kids[1], fn[1])
                return
        self.bind(scope, left, "?", None)

    def loop_target(self, scope, target, source):
        self.bind(scope, target, "e", source)

    # -- imports --------------------------------------------------------------
    def import_(self, node, scope, typing):
        line = node.start_point[0] + 1
        for item in node.children_by_field_name("name"):
            if item.type == "aliased_import":
                module = self.text(item.child_by_field_name("name"))
                self.f.imports.append(Import(scope, module, None, self.text(item.child_by_field_name("alias")), 0, line, typing))
            else:
                module = self.text(item)
                self.f.imports.append(Import(scope, module, None, module.split(".")[0], 0, line, typing))

    def from_(self, node, scope, typing):
        line = node.start_point[0] + 1
        source = node.child_by_field_name("module_name")
        level, module = 0, ""
        if source.type == "relative_import":
            for part in source.children:
                if part.type == "import_prefix":
                    level = self.text(part).count(".")
                elif part.type == "dotted_name":
                    module = self.text(part)
        else:
            module = self.text(source)
        for item in node.children_by_field_name("name"):
            if item.type == "aliased_import":
                name, alias = self.text(item.child_by_field_name("name")), self.text(item.child_by_field_name("alias"))
            else:
                name = alias = self.text(item)
            self.f.imports.append(Import(scope, module, name, alias, level, line, typing))
        if any(c.type == "wildcard_import" for c in node.children):
            self.f.imports.append(Import(scope, module, None, None, level, line, typing, star=True))


def dotted(text: str):
    parts = text.split(".")
    expr = ("n", parts[0])
    for part in parts[1:]:
        expr = ("a", expr, part)
    return expr


def root_name(expr):
    while expr and expr[0] in "aci":
        expr = expr[1]
    return expr[1] if expr and expr[0] == "n" else None
