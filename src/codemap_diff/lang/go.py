"""Go adapter."""
from __future__ import annotations

import re

import tree_sitter_go
from tree_sitter import Language, Parser, Query

from ..facts import Facts, Import, one_line
from .base import Reader

LANGUAGE = Language(tree_sitter_go.language())
PARSER = Parser(LANGUAGE)
QUERY = Query(
    LANGUAGE,
    """
    (import_spec) @import
    (function_declaration) @function
    (method_declaration) @method
    (func_literal) @lambda
    (short_var_declaration) @short
    [(var_spec) (const_spec)] @var
    (range_clause) @range
    (receive_statement) @receive
    [(call_expression) (type_conversion_expression)] @call
    (composite_literal) @literal
    (selector_expression operand: (identifier)) @selector
    (qualified_type) @qualified
    (comment) @comment
    """,
)
VERSION = re.compile(r"^v\d+$")


def parse(path: str, src: bytes, keep: bool = False) -> Facts:
    return GoReader(path, src, keep).read(PARSER, QUERY)


class GoReader(Reader):
    LANG = "go"
    ORDER = {"import": 0, "function": 1, "method": 1, "short": 2, "var": 2, "range": 2, "receive": 2, "lambda": 3}

    # -- expressions ---------------------------------------------------------------------------
    def ex(self, node):
        if node is None:
            return None
        kind = node.type
        if kind in ("identifier", "type_identifier"):
            return ("n", self.text(node))
        if kind == "selector_expression":
            return ("a", self.ex(node.child_by_field_name("operand")), self.text(node.child_by_field_name("field")))
        if kind == "call_expression":
            fn, args = node.child_by_field_name("function"), node.child_by_field_name("arguments")
            if fn.type == "identifier" and self.text(fn) in ("new", "make"):
                first = self.inner(args)
                typed = self.tx(first) if first is not None else None
                return ("t", typed) if typed else None
            callee = self.ex(fn)
            return ("c", callee) if callee else None
        if kind in ("unary_expression", "parenthesized_expression", "slice_expression", "expression_list", "type_instantiation_expression"):
            value = self.ex(node.child_by_field_name("operand") or self.inner(node))
            return ("i", value) if value and kind == "unary_expression" and node.children[0].type == "<-" else value
        if kind in ("composite_literal", "type_assertion_expression"):
            typed = self.tx(node.child_by_field_name("type"))
            return ("t", typed) if typed else None
        if kind == "type_conversion_expression":
            typed = self.tx(node.child_by_field_name("type"))
            return ("c", typed[1] if typed[0] == "g" else typed) if typed else None
        if kind == "index_expression":
            value = self.ex(node.child_by_field_name("operand"))
            return ("i", value) if value else None
        return None

    @staticmethod
    def inner(node):
        return next((c for c in node.named_children if c.type != "comment"), None) if node is not None else None

    def tx(self, node):
        if node is None:
            return None
        kind = node.type
        if kind in ("type_identifier", "identifier"):
            return ("n", self.text(node))
        if kind in ("qualified_type", "selector_expression"):
            package, name = node.child_by_field_name("package") or node.child_by_field_name("operand"), node.child_by_field_name("name") or node.child_by_field_name("field")
            return ("a", self.ex(package) or ("n", self.text(package)), self.text(name))
        if kind in ("pointer_type", "parenthesized_type", "type_elem", "type_constraint", "unary_expression"):
            return self.tx(self.inner(node))
        if kind in ("slice_type", "array_type", "implicit_length_array_type"):
            return ("g", ("n", "[]"), (self.tx(node.child_by_field_name("element")),))
        if kind == "map_type":
            return ("g", ("n", "map"), (self.tx(node.child_by_field_name("key")), self.tx(node.child_by_field_name("value"))))
        if kind == "channel_type":
            return ("g", ("n", "chan"), (self.tx(node.child_by_field_name("value")),))
        if kind == "generic_type":
            base, args = self.tx(node.child_by_field_name("type")), node.child_by_field_name("type_arguments")
            return ("g", base, tuple(self.tx(a) for a in args.named_children) if args else ()) if base else None
        return None

    # -- definitions ---------------------------------------------------------------------------
    def start(self, root):
        """Types come first: methods stand outside of them, and sometimes in another file."""
        self.aliases, self.used = set(), set()
        self.types: dict[str, int] = {}
        for node in root.named_children:
            if node.type == "package_clause":
                self.f.package = self.text(node.named_children[0])
            elif node.type == "type_declaration":
                specs = [c for c in node.named_children if c.type in ("type_spec", "type_alias")]
                for spec in specs:
                    self.type(spec, node if len(specs) == 1 else spec)
        for node in root.named_children:
            if node.type == "method_declaration":
                name = self.receiver(node)[1]
                if name and name not in self.types:
                    self.types[name] = self.define(node, name, "class", -1, form="part", sig=f"type {name}")

    def type(self, spec, outer):
        value = spec.child_by_field_name("type")
        kind = value.type if value is not None else ""
        body = value if kind in ("struct_type", "interface_type") else None
        name = self.text(spec.child_by_field_name("name"))
        head = bytes(self.clean[spec.start_byte: body.start_byte if body else spec.end_byte]).rstrip()
        word = {"struct_type": " struct", "interface_type": " interface"}.get(kind, "")
        index = self.define(spec, name, "class", -1, outer=outer, body=body, form=word.strip() or "type", sig=one_line(b"type " + head) + word)
        self.types.setdefault(name, index)
        d = self.f.defs[index]
        if kind == "struct_type":
            for field in self.inner(value).named_children if self.inner(value) is not None else ():
                if field.type != "field_declaration":
                    continue
                hint = field.child_by_field_name("type")
                names, typed = field.children_by_field_name("name"), self.tx(hint)
                for n in names:
                    self.attribute(index, self.text(n), "t", typed, index)
                if not names and typed:                                           # an embedded type lends its methods
                    self.extend(d, typed, hint)
                    self.attribute(index, (typed[1] if typed[0] == "g" else typed)[-1], "t", typed, index)
        elif kind == "interface_type":
            for item in value.named_children:
                if item.type == "method_elem":
                    m = self.define(item, self.text(item.child_by_field_name("name")), "method", index)
                    self.result(item, m)
                elif item.type == "type_elem" and item.named_child_count == 1:
                    typed = self.tx(item)
                    if typed:
                        self.extend(d, typed, item)
        elif value is not None:
            typed = self.tx(value)
            if typed and (spec.type == "type_alias" or typed[0] != "g"):
                self.extend(d, typed, value)
            elif typed and typed[1] in (("n", "[]"), ("n", "map")):               # type errorMsgs []*Error
                self.attribute(index, "[]", "t", typed[2][-1], index)
        return index

    def extend(self, d, expr, node):
        d.bases.append(expr)
        d.base_text.append(one_line(self.src[node.start_byte:node.end_byte], 200))

    def receiver(self, node):
        """(name, type name) of the receiver of a method."""
        for p in node.child_by_field_name("receiver").named_children:
            if p.type == "parameter_declaration":
                typed = self.tx(p.child_by_field_name("type"))
                base = typed[1] if typed and typed[0] == "g" else typed
                name = p.child_by_field_name("name")
                return (self.text(name) if name is not None else None), (base[1] if base and base[0] == "n" else None)
        return None, None

    def on_function(self, node, scope):
        name = self.text(node.child_by_field_name("name"))
        index = self.define(node, name, "function", -1, body=node.child_by_field_name("body"))
        self.result(node, index)
        self.params(node, index)
        return index

    def on_method(self, node, scope):
        this, owner = self.receiver(node)
        if owner is None:
            return self.on_function(node, scope)
        cls = self.types[owner]
        index = self.define(node, self.text(node.child_by_field_name("name")), "method", cls, body=node.child_by_field_name("body"), within=-1)
        if this:
            self.set(index, this, "s", None)
        self.result(node, index)
        self.params(node, index)
        return index

    def result(self, node, index):
        out = node.child_by_field_name("result")
        if out is not None and out.type == "parameter_list":
            first = self.inner(out)
            out = first.child_by_field_name("type") if first is not None else None
        self.f.defs[index].returns = self.tx(out)

    def params(self, node, scope):
        params = node.child_by_field_name("parameters")
        for p in params.named_children if params is not None else ():
            if p.type in ("parameter_declaration", "variadic_parameter_declaration"):
                typed = self.tx(p.child_by_field_name("type"))
                if typed and p.type == "variadic_parameter_declaration":
                    typed = ("g", ("n", "[]"), (typed,))
                for name in p.children_by_field_name("name"):
                    self.set(scope, self.text(name), "t", typed)

    # -- names ---------------------------------------------------------------------------------
    def on_lambda(self, node, scope):
        self.params(node, scope)

    def on_short(self, node, scope):
        self.pairs(scope, node.child_by_field_name("left").named_children, node.child_by_field_name("right").named_children)

    def pairs(self, scope, left, right):
        for i, name in enumerate(left):
            if name.type == "identifier" and self.text(name) != "_":
                value = self.ex(right[i]) if len(left) == len(right) else self.ex(right[0]) if i == 0 and right else None
                self.set(scope, self.text(name), "v", value)

    def on_var(self, node, scope):
        names, typed, value = node.children_by_field_name("name"), self.tx(node.child_by_field_name("type")), node.child_by_field_name("value")
        if typed:
            for n in names:
                self.set(scope, self.text(n), "t", typed)
        else:
            self.pairs(scope, names, value.named_children if value is not None else [])

    def on_range(self, node, scope):
        left = node.child_by_field_name("left")
        if left is not None:
            names = [n for n in left.named_children if n.type == "identifier"]
            for n in names[:-1]:
                self.set(scope, self.text(n), "?", None)
            if names:
                self.set(scope, self.text(names[-1]), "e", self.ex(node.child_by_field_name("right")))

    def on_receive(self, node, scope):
        """case x := <-queue"""
        left = node.child_by_field_name("left")
        if left is not None:
            self.pairs(scope, left.named_children, [node.child_by_field_name("right")])

    # -- links ---------------------------------------------------------------------------------
    def on_import(self, node, scope):
        module = "".join(self.text(c) for c in node.child_by_field_name("path").named_children)
        name, line = node.child_by_field_name("name"), node.start_point[0] + 1
        self.cuts[-1].append((node.start_byte, node.end_byte))
        if name is not None and name.type == "dot":
            self.f.imports.append(Import(-1, module, None, None, 0, line, star=True))
            return
        alias = self.text(name) if name is not None else package_name(module)
        self.f.imports.append(Import(-1, module, None, None if alias == "_" else alias, 0, line))
        self.aliases.add(alias)

    def on_call(self, node, scope):
        if node.type == "call_expression":
            fn = node.child_by_field_name("function")
            if fn.type == "identifier" and self.text(fn) in ("new", "make"):
                return
            callee = self.ex(fn)
        else:
            whole = self.ex(node)
            callee = whole[1] if whole else None
        self.call(node, scope, callee)

    def on_literal(self, node, scope):
        """Server{...} makes a Server."""
        typed = self.tx(node.child_by_field_name("type"))
        if typed and typed[0] == "g":
            typed = typed[1] if typed[1] not in (("n", "[]"), ("n", "map")) else None
        self.call(node, scope, typed and ("t", typed))

    def use(self, package, name, node):
        key = (self.text(package), self.text(name))
        if key[0] in self.aliases and key not in self.used:
            self.used.add(key)
            self.f.uses.append((*key, node.start_point[0] + 1))

    def on_selector(self, node, scope):
        self.use(node.child_by_field_name("operand"), node.child_by_field_name("field"), node)

    def on_qualified(self, node, scope):
        self.use(node.child_by_field_name("package"), node.child_by_field_name("name"), node)


def package_name(module: str) -> str:
    """The usual name of a package, from its address."""
    parts = [p for p in module.split("/") if not VERSION.match(p)] or [module]
    name = re.sub(r"\.v\d+$", "", parts[-1])
    return re.sub(r"^go-|[-.]go$", "", name).replace("-", "_")
