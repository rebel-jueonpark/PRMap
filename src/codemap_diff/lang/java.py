"""Java adapter."""
from __future__ import annotations

import tree_sitter_java
from tree_sitter import Language, Parser, Query

from ..facts import Facts, Import, one_line
from .base import OPENING, Reader, either

LANGUAGE = Language(tree_sitter_java.language())
PARSER = Parser(LANGUAGE)
QUERY = Query(
    LANGUAGE,
    """
    (package_declaration) @package
    (import_declaration) @import
    [(class_declaration) (interface_declaration) (enum_declaration) (record_declaration) (annotation_type_declaration)] @class
    [(method_declaration) (constructor_declaration) (compact_constructor_declaration)] @method
    (field_declaration) @field
    (constant_declaration) @field
    (enum_constant) @constant
    (local_variable_declaration) @local
    (resource) @resource
    (enhanced_for_statement) @for
    (instanceof_expression) @instanceof
    (lambda_expression) @lambda
    (assignment_expression) @assign
    (method_invocation) @call
    (object_creation_expression) @new
    (explicit_constructor_invocation) @super
    (method_reference) @reference
    (line_comment) @comment
    (block_comment) @comment
    """,
)
FORMS = {"interface_declaration": "interface", "enum_declaration": "enum", "record_declaration": "record", "annotation_type_declaration": "annotation"}


def parse(path: str, src: bytes, keep: bool = False) -> Facts:
    return JavaReader(path, src, keep).read(PARSER, QUERY)


class JavaReader(Reader):
    LANG = "java"
    ORDER = {"package": 0, "import": 0, "class": 1, "method": 1, "field": 2, "constant": 2, "local": 2, "for": 2, "resource": 2, "instanceof": 2, "lambda": 3}

    # -- expressions ---------------------------------------------------------------------------
    def ex(self, node):
        if node is None:
            return None
        kind = node.type
        if kind in ("identifier", "type_identifier"):
            return ("n", self.text(node))
        if kind == "this":
            return ("n", "this")
        if kind == "super":
            return ("c", ("n", "super"))
        if kind == "field_access":
            if node.child_by_field_name("field").type == "this":                  # Outer.this
                return ("t", self.ex(node.child_by_field_name("object")))
            return ("a", self.ex(node.child_by_field_name("object")), self.text(node.child_by_field_name("field")))
        if kind == "scoped_identifier":
            return ("a", self.ex(node.child_by_field_name("scope")), self.text(node.child_by_field_name("name")))
        if kind == "method_invocation":
            return ("c", self.callee(node))
        if kind == "object_creation_expression":
            typed = self.tx(node.child_by_field_name("type"))
            return ("t", typed) if typed else None
        if kind == "cast_expression":
            typed = self.tx(node.child_by_field_name("type"))
            return ("t", typed) if typed else None
        if kind == "parenthesized_expression":
            return self.ex(self.inner(node))
        if kind == "array_access":
            value = self.ex(node.child_by_field_name("array"))
            return ("i", value) if value else None
        if kind == "ternary_expression":
            return either([self.ex(node.child_by_field_name("consequence")), self.ex(node.child_by_field_name("alternative"))])
        if kind == "assignment_expression":
            return self.ex(node.child_by_field_name("right"))
        return None

    @staticmethod
    def inner(node):
        return next((c for c in node.named_children if "comment" not in c.type), None) if node is not None else None

    def callee(self, node):
        name, owner = self.text(node.child_by_field_name("name")), node.child_by_field_name("object")
        return ("a", self.ex(owner), name) if owner is not None else ("n", name)

    def tx(self, node):
        if node is None:
            return None
        kind = node.type
        if kind in ("type_identifier", "identifier"):
            name = self.text(node)
            return ("n", name) if name != "var" else None
        if kind == "scoped_type_identifier":
            kids = [c for c in node.named_children if "annotation" not in c.type]
            return ("a", self.tx(kids[0]), self.text(kids[-1])) if len(kids) > 1 else self.tx(kids[0]) if kids else None
        if kind == "generic_type":
            kids = node.named_children
            args = kids[-1] if kids[-1].type == "type_arguments" else None
            base = self.tx(kids[0])
            return ("g", base, tuple(self.tx(a) for a in args.named_children) if args is not None else ()) if base else None
        if kind == "array_type":
            return ("g", ("n", "[]"), (self.tx(node.child_by_field_name("element")),))
        if kind == "wildcard":
            return self.tx(node.named_children[-1]) if node.named_child_count else None
        if kind == "annotated_type":
            return self.tx(node.named_children[-1])
        return None

    # -- definitions ---------------------------------------------------------------------------
    def on_package(self, node, scope):
        self.f.package = self.text(next(c for c in node.named_children if c.type in ("scoped_identifier", "identifier")))
        self.cuts[-1].append((node.start_byte, node.end_byte))

    def head(self, node, body):
        """(signature, annotations and modifiers that matter)"""
        mods = next((c for c in node.named_children if c.type == "modifiers"), None)
        notes = [c for c in mods.named_children if "annotation" in c.type] if mods is not None else []
        end = body.start_byte if body is not None else node.end_byte
        sig = one_line(OPENING.sub(b"", self.without(node.start_byte, end, [(c.start_byte, c.end_byte) for c in notes])))
        words = {c.type for c in mods.children} if mods is not None else set()
        return sig, [one_line(bytes(self.clean[c.start_byte:c.end_byte]), 200) for c in notes] + [w for w in ("abstract", "static") if w in words]

    def on_class(self, node, scope):
        name, body = self.text(node.child_by_field_name("name")), node.child_by_field_name("body")
        if self.sealed(scope):
            self.set(scope, name, "?", None)
            return None
        sig, marks = self.head(node, body)
        index = self.define(node, name, "class", scope, body=body, marks=marks, sig=sig, form=FORMS.get(node.type, ""))
        d = self.f.defs[index]
        for part in node.named_children:
            if part.type in ("superclass", "super_interfaces", "extends_interfaces"):
                kids = part.named_children
                for t in kids[0].named_children if kids and kids[0].type == "type_list" else kids:
                    typed = self.tx(t)
                    if typed:
                        d.bases.append(typed)
                        d.base_text.append(one_line(self.src[t.start_byte:t.end_byte], 200))
        if node.type == "record_declaration":
            for p in node.child_by_field_name("parameters").named_children:
                if p.type == "formal_parameter":
                    self.attribute(index, self.text(p.child_by_field_name("name")), "t", self.tx(p.child_by_field_name("type")), index)
        return index

    def on_method(self, node, scope):
        up = node.parent
        if scope < 0 or self.f.defs[scope].kind != "class" or up.parent is not None and up.parent.type == "object_creation_expression":
            self.params(node, scope)                                              # in an anonymous class: part of what surrounds it
            return None
        body = node.child_by_field_name("body")
        sig, marks = self.head(node, body)
        if body is None and "abstract" not in marks and self.f.defs[scope].form != "annotation":
            marks.append("abstract")
        index = self.define(node, self.text(node.child_by_field_name("name")), "method", scope, body=body, marks=marks, sig=sig)
        self.set(index, "this", "s", None)
        self.f.defs[index].returns = self.tx(node.child_by_field_name("type"))
        self.params(node, index)
        return index

    def params(self, node, scope):
        params = node.child_by_field_name("parameters")
        for p in params.named_children if params is not None else ():
            if p.type == "formal_parameter":
                self.set(scope, self.text(p.child_by_field_name("name")), "t", self.tx(p.child_by_field_name("type")))
            elif p.type == "spread_parameter":
                hint, name = p.named_children[-2] if p.named_child_count > 1 else None, p.named_children[-1]
                if name.type == "variable_declarator":
                    self.set(scope, self.text(name.child_by_field_name("name")), "t", ("g", ("n", "[]"), (self.tx(hint),)))

    # -- names ---------------------------------------------------------------------------------
    def on_field(self, node, scope):
        if scope < 0:
            return
        typed = self.tx(node.child_by_field_name("type"))
        for d in node.children_by_field_name("declarator"):
            name = self.text(d.child_by_field_name("name"))
            if self.f.defs[scope].kind == "class":
                self.attribute(scope, name, "t", typed, scope)
            else:
                self.set(scope, name, "t", typed)

    def on_constant(self, node, scope):
        if scope >= 0:
            self.attribute(scope, self.text(node.child_by_field_name("name")), "t", ("n", self.f.defs[scope].name), scope)

    def on_local(self, node, scope):
        typed = self.tx(node.child_by_field_name("type"))
        for d in node.children_by_field_name("declarator"):
            self.set(scope, self.text(d.child_by_field_name("name")), "t" if typed else "v", typed or self.ex(d.child_by_field_name("value")))

    def on_resource(self, node, scope):
        name = node.child_by_field_name("name")
        if name is not None:
            typed = self.tx(node.child_by_field_name("type"))
            self.set(scope, self.text(name), "t" if typed else "v", typed or self.ex(node.child_by_field_name("value")))

    def on_for(self, node, scope):
        typed = self.tx(node.child_by_field_name("type"))
        self.set(scope, self.text(node.child_by_field_name("name")), "t" if typed else "e", typed or self.ex(node.child_by_field_name("value")))

    def on_instanceof(self, node, scope):
        """if (x instanceof Foo foo)"""
        name = node.child_by_field_name("name")
        if name is not None:
            self.set(scope, self.text(name), "t", self.tx(node.child_by_field_name("right")))

    def on_lambda(self, node, scope):
        params = node.child_by_field_name("parameters")
        if params.type == "identifier":
            self.set(scope, self.text(params), "?", None)
        elif params.type == "inferred_parameters":
            for p in params.named_children:
                self.set(scope, self.text(p), "?", None)
        else:
            self.params(node, scope)

    def on_assign(self, node, scope):
        left = node.child_by_field_name("left")
        if left.type == "field_access" and left.child_by_field_name("object").type == "this":
            cls = self.class_of(scope)
            if cls is not None:
                self.attribute(cls, self.text(left.child_by_field_name("field")), "v", self.ex(node.child_by_field_name("right")), scope)

    # -- links ---------------------------------------------------------------------------------
    def on_call(self, node, scope):
        self.call(node, scope, self.callee(node))

    def on_new(self, node, scope):
        typed = self.tx(node.child_by_field_name("type"))
        if typed:
            self.call(node, scope, typed if typed[0] == "g" else ("g", typed, ()))       # a class, never a method

    def on_super(self, node, scope):
        pass                                                                      # super(...) is implied by the inheritance

    def on_reference(self, node, scope):
        kids = node.named_children
        if len(kids) == 2 and kids[1].type == "identifier":
            self.call(node, scope, ("a", self.ex(kids[0]) or self.tx(kids[0]), self.text(kids[1])))

    def on_import(self, node, scope):
        line = node.start_point[0] + 1
        self.cuts[-1].append((node.start_byte, node.end_byte))
        name = self.text(next(c for c in node.named_children if c.type in ("scoped_identifier", "identifier")))
        if any(c.type == "asterisk" for c in node.children):
            self.f.imports.append(Import(-1, name, None, None, 0, line, star=True))
        else:
            module, _, last = name.rpartition(".")
            self.f.imports.append(Import(-1, module, last, last, 0, line))
