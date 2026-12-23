"""TypeScript and JavaScript adapter, with JSX."""
from __future__ import annotations

import tree_sitter_typescript
from tree_sitter import Language, Parser, Query

from ..facts import Facts, Import, one_line
from .base import OPENING, Reader, either

QUERY = """
    [(class_declaration) (abstract_class_declaration) (interface_declaration) (enum_declaration) (type_alias_declaration)] @class
    (class) @class_value
    [(function_declaration) (generator_function_declaration) (function_signature)] @function
    [(method_definition) (abstract_method_signature) (method_signature)] @method
    [(public_field_definition) (property_signature)] @field
    (variable_declarator) @variable
    [(internal_module) (module)] @namespace
    (pair value: [(arrow_function) (function_expression) (generator_function)]) @pair
    (assignment_expression) @assign
    [(arrow_function) (function_expression) (generator_function)] @lambda
    (for_in_statement) @for
    (catch_clause) @catch
    (import_statement) @import
    (export_statement) @export
    (call_expression) @call
    (new_expression) @new
    (comment) @comment
"""
JSX = "[(jsx_opening_element) (jsx_self_closing_element)] @jsx"
LANGUAGES = {"ts": Language(tree_sitter_typescript.language_typescript()), "tsx": Language(tree_sitter_typescript.language_tsx())}
TOOLS = {k: (Parser(v), Query(v, QUERY + (JSX if k == "tsx" else ""))) for k, v in LANGUAGES.items()}
FORMS = {"interface_declaration": "interface", "enum_declaration": "enum", "type_alias_declaration": "type"}
FUNCTIONS = ("arrow_function", "function_expression", "generator_function")
WRAPPERS = ("memo", "observer", "forwardRef")
NAMES = ("identifier", "type_identifier", "shorthand_property_identifier", "property_identifier", "private_property_identifier", "shorthand_property_identifier_pattern")


def parse(path: str, src: bytes, keep: bool = False) -> Facts:
    ending = path.rsplit(".", 1)[-1].lower()
    return ScriptReader(path, src, keep).read(*TOOLS["ts" if ending in ("ts", "mts", "cts") else "tsx"])


class ScriptReader(Reader):
    LANG = "typescript"
    ORDER = {"import": 0, "export": 0, "class": 1, "function": 1, "method": 1, "variable": 1, "field": 1, "namespace": 1, "pair": 1, "assign": 2, "lambda": 3, "class_value": 3}

    def __init__(self, *args):
        super().__init__(*args)
        self.objects: dict[int, int] = {}              # definitions that are object literals

    # -- expressions ---------------------------------------------------------------------------
    def ex(self, node):
        if node is None:
            return None
        kind = node.type
        if kind in NAMES:
            return ("n", self.text(node))
        if kind == "this":
            return ("n", "this")
        if kind == "super":
            return ("c", ("n", "super"))
        if kind in ("member_expression", "nested_identifier"):
            name = node.child_by_field_name("property")
            return ("a", self.ex(node.child_by_field_name("object")), self.text(name)) if name else None
        if kind == "call_expression":
            callee = self.ex(node.child_by_field_name("function"))
            if callee and (callee[-1] in WRAPPERS or str(callee[-1]).startswith("with")):      # memo(Card) is still Card
                return either([("c", callee), self.ex(self.inner(node.child_by_field_name("arguments")))])
            return ("c", callee) if callee else None
        if kind == "new_expression":
            callee = self.ex(node.child_by_field_name("constructor"))
            return ("c", callee) if callee else None
        if kind in ("await_expression", "parenthesized_expression", "non_null_expression", "satisfies_expression"):
            return self.ex(self.inner(node))
        if kind == "as_expression":
            kids = node.named_children
            typed = self.tx(kids[1]) if len(kids) > 1 else None
            return ("t", typed) if typed else self.ex(kids[0]) if kids else None
        if kind == "type_assertion":
            kids = node.named_children
            typed = self.tx(self.inner(kids[0])) if kids else None
            return ("t", typed) if typed else None
        if kind == "subscript_expression":
            value = self.ex(node.child_by_field_name("object"))
            return ("i", value) if value else None
        if kind == "binary_expression":
            sign = node.child_by_field_name("operator")
            if sign is not None and sign.type in ("||", "??", "&&"):
                return either([self.ex(node.child_by_field_name("left")), self.ex(node.child_by_field_name("right"))])
            return None
        if kind == "ternary_expression":
            return either([self.ex(node.child_by_field_name("consequence")), self.ex(node.child_by_field_name("alternative"))])
        if kind == "assignment_expression":
            return self.ex(node.child_by_field_name("right"))
        if kind == "array":
            for child in node.named_children:
                item = self.ex(child)
                if item:
                    return ("l", item)
        return None

    @staticmethod
    def inner(node):
        return next((c for c in node.named_children if c.type != "comment"), None) if node is not None else None

    def tx(self, node):
        """A type."""
        if node is None:
            return None
        kind = node.type
        if kind in ("type_identifier", "identifier"):
            return ("n", self.text(node))
        if kind == "nested_type_identifier":
            return ("a", self.ex(node.child_by_field_name("module")), self.text(node.child_by_field_name("name")))
        if kind == "generic_type":
            base = self.tx(node.child_by_field_name("name"))
            args = node.child_by_field_name("type_arguments")
            if base == ("n", "ReturnType") and args and args.named_children[0].type == "type_query":
                value = self.ex(self.inner(args.named_children[0]))
                return ("v", ("c", value)) if value else None
            return ("g", base, tuple(self.tx(a) for a in args.named_children) if args else ()) if base else None
        if kind in ("array_type", "tuple_type"):
            return ("g", ("n", "[]"), (self.tx(self.inner(node)),))
        if kind in ("type_annotation", "readonly_type", "parenthesized_type", "optional_type", "rest_type"):
            return self.tx(self.inner(node))
        if kind in ("union_type", "intersection_type"):
            return either([self.tx(c) for c in node.named_children])
        if kind == "type_query":                                                  # typeof x
            value = self.ex(self.inner(node))
            return ("v", value) if value else None
        if kind == "lookup_type":                                                 # Foo["bar"]
            kids = node.named_children
            owner, key = self.tx(kids[0]), self.string_in(kids[1]) if len(kids) > 1 and kids[1].type == "literal_type" else None
            return ("v", ("a", ("t", owner), key)) if owner and key else None
        return None

    # -- definitions ---------------------------------------------------------------------------
    @staticmethod
    def wrap(node):
        """The export around a declaration, if there is one."""
        up = node.parent
        while up is not None and up.type in ("lexical_declaration", "variable_declaration", "ambient_declaration") and up.named_child_count == 1:
            node, up = up, up.parent
        return up if up is not None and up.type == "export_statement" else node

    def marks(self, node, outer):
        found = [c for n in {node.id: node, outer.id: outer}.values() for c in n.named_children if c.type == "decorator"]
        prev = node.prev_sibling                                                  # decorators of methods stand beside them
        while prev is not None and prev.type == "decorator":
            found.insert(0, prev)
            prev = prev.prev_sibling
        return [one_line(bytes(self.clean[d.start_byte:d.end_byte]), 200) for d in found]

    def exported(self, node, index):
        """An exported definition says so in its signature: that is what other files may rely on."""
        up = node.parent
        while up is not None and up.type in ("lexical_declaration", "variable_declaration", "ambient_declaration"):
            up = up.parent
        if up is None or up.type != "export_statement":
            return
        d, default = self.f.defs[index], any(c.type == "default" for c in up.children)
        d.sig = ("export default " if default else "export ") + d.sig
        if default and d.name != "default":
            self.set(-1, "default", "v", ("n", d.name))

    def on_class(self, node, scope):
        name = node.child_by_field_name("name")
        if self.sealed(scope) or name is None:
            if name is not None:
                self.set(scope, self.text(name), "?", None)
                self.skip_to = node.end_byte if node.type in FORMS else 0          # a class inside a function belongs to it
            return None
        return self.open_class(node, self.text(name), scope)

    def on_class_value(self, node, scope):
        """export default class { }, and const Foo = class { }"""
        up = node.parent
        if scope < 0 and up.type == "export_statement":
            return self.open_class(node, "default", scope)
        return None

    def open_class(self, node, name, scope):
        body, outer = node.child_by_field_name("body"), self.wrap(node)
        form = FORMS.get(node.type, "")
        if form == "type":
            value = node.child_by_field_name("value")
            body = value if value is not None and value.type in ("object_type", "intersection_type") else None
        index = self.define(node, name, "class", scope, outer=outer, body=body, marks=self.marks(node, outer), form=form)
        d = self.f.defs[index]
        if form == "type":
            value = node.child_by_field_name("value")
            options = value.named_children if value is not None and value.type == "intersection_type" else [value] if value is not None and value.type in ("type_identifier", "generic_type", "nested_type_identifier") else []
            self.extend(d, options)
        for clause in node.named_children:
            for part in [clause, *clause.named_children] if clause.type == "class_heritage" else [clause]:
                if part.type in ("extends_clause", "implements_clause", "extends_type_clause"):
                    self.extend(d, [c for c in part.named_children if c.type != "type_arguments"])
        self.exported(node, index)
        return index

    def extend(self, d, nodes):
        for n in nodes:
            expr = self.tx(n) or self.ex(n)
            if expr:
                d.bases.append(expr)
                d.base_text.append(one_line(self.src[n.start_byte:n.end_byte], 200))

    def on_function(self, node, scope):
        name = node.child_by_field_name("name")
        if self.sealed(scope):
            if name is not None:
                self.set(scope, self.text(name), "?", None)
            self.params(node, scope)
            return None
        outer = self.wrap(node)
        text = self.text(name) if name is not None else "default"
        index = self.define(node, text, "function", scope, outer=outer, body=node.child_by_field_name("body"))
        self.finish_function(node, index)
        self.exported(node, index)
        return index

    def on_method(self, node, scope):
        name = node.child_by_field_name("name")
        if scope < 0 or self.f.defs[scope].kind != "class" or node.parent.type not in ("class_body", "interface_body", "object_type") and node.parent.id != self.objects.get(scope) or name is None:
            self.params(node, scope)                                              # a method of an object literal
            return None
        kinds = {c.type for c in node.children}
        marks = self.marks(node, node) + [k for k in ("static", "get", "set", "abstract") if k in kinds]
        if node.type == "abstract_method_signature" and "abstract" not in marks:
            marks.append("abstract")
        index = self.define(node, self.text(name).strip("\"'"), "method", scope, body=node.child_by_field_name("body"), marks=marks)
        self.set(index, "this", "S" if "static" in marks else "s", None)
        self.finish_function(node, index, scope)
        return index

    def on_pair(self, node, scope):
        """{ load: () => ... } in an object that holds functions."""
        if node.parent.id != self.objects.get(scope, 0):
            return None
        value = node.child_by_field_name("value")
        index = self.define(node, self.text(node.child_by_field_name("key")).strip("\"'"), "method", scope, body=value.child_by_field_name("body"))
        self.set(index, "this", "s", None)
        self.seen.add(value.id)
        self.finish_function(value, index)
        return index

    def on_namespace(self, node, scope):
        name = node.child_by_field_name("name")
        if name is None or name.type != "identifier" or self.sealed(scope):       # declare module "x" describes something outside
            return None
        up = node.parent
        index = self.define(node, self.text(name), "class", scope, outer=up if up.type in ("expression_statement", "export_statement") else node, body=node.child_by_field_name("body"), form="namespace")
        self.exported(node, index)
        return index

    def on_field(self, node, scope):
        name = node.child_by_field_name("name")
        if scope < 0 or self.f.defs[scope].kind != "class" or name is None:
            return None
        text = self.text(name).strip("\"'")
        value, hint = node.child_by_field_name("value"), node.child_by_field_name("type")
        if value is not None and value.type in FUNCTIONS:
            static = any(c.type == "static" for c in node.children)
            index = self.define(node, text, "method", scope, body=value.child_by_field_name("body"), marks=self.marks(node, node) + (["static"] if static else []))
            self.set(index, "this", "S" if static else "s", None)
            self.seen.add(value.id)
            self.finish_function(value, index)
            return index
        self.attribute(scope, text, "t", self.tx(hint), scope)
        self.attribute(scope, text, "v", self.ex(value), scope)
        return None

    def on_variable(self, node, scope):
        name, value, hint = (node.child_by_field_name(k) for k in ("name", "value", "type"))
        if name is None:
            return None
        if self.required(name, value, scope):
            return None
        fn, wrapped = self.function_in(value)
        top = name.type == "identifier" and (scope < 0 or self.f.defs[scope].form == "namespace") and self.at_top(node)
        if top and value is not None and value.type == "object" and any(
            c.type == "method_definition" or c.type == "pair" and c.child_by_field_name("value").type in FUNCTIONS for c in value.named_children
        ):
            index = self.define(node, self.text(name), "class", scope, outer=self.wrap(node), body=value, form="object")
            self.objects[index] = value.id
            self.exported(node, index)
            return index
        if fn is not None and top:
            kind = "class" if fn.type == "class" else "function"
            body, outer = fn.child_by_field_name("body"), self.wrap(node)
            head = OPENING.sub(b"", bytes(self.clean[node.start_byte: body.start_byte if body else node.end_byte]))
            index = self.define(node, self.text(name), kind, scope, outer=outer, body=value if wrapped else body, sig=one_line(head) + (" …)" if wrapped else ""))
            self.seen.add(fn.id)
            if kind == "function":
                self.finish_function(fn, index)
            self.exported(node, index)
            return index
        if hint is not None:
            self.pattern(scope, name, "t", self.tx(hint))
        if value is not None or hint is None:
            self.pattern(scope, name, "v", self.ex(value))
        return None

    @staticmethod
    def at_top(node):
        up = node.parent
        while up is not None and up.type in ("lexical_declaration", "variable_declaration", "export_statement", "ambient_declaration"):
            up = up.parent
        return up is None or up.type == "program" or up.type == "statement_block" and up.parent is not None and up.parent.type in ("internal_module", "module")

    def function_in(self, value, depth=0):
        """The function a value is, also inside memo(...), forwardRef(...) and the like."""
        if value is None or depth > 3:
            return None, False
        if value.type in FUNCTIONS or value.type == "class":
            return value, depth > 0
        if value.type == "call_expression":
            args = value.child_by_field_name("arguments")
            first = self.inner(args) if args is not None else None
            if first is not None and (first.type in FUNCTIONS or first.type == "call_expression"):
                return self.function_in(first, depth + 1)
        if value.type in ("as_expression", "satisfies_expression", "parenthesized_expression"):
            return self.function_in(self.inner(value), depth)
        return None, False

    def finish_function(self, node, index, cls=None):
        """Parameters and result."""
        d = self.f.defs[index]
        d.returns = self.tx(node.child_by_field_name("return_type"))
        self.params(node, index, cls)

    def params(self, node, scope, cls=None):
        single = node.child_by_field_name("parameter")                            # x => ...
        if single is not None:
            self.set(scope, self.text(single), "?", None)
        params = node.child_by_field_name("parameters")
        for p in params.named_children if params is not None else ():
            if p.type not in ("required_parameter", "optional_parameter"):
                continue
            name, typed = p.child_by_field_name("pattern"), self.tx(p.child_by_field_name("type"))
            if name is None:
                continue
            if name.type == "rest_pattern":
                name = self.inner(name)
            value = self.ex(p.child_by_field_name("value"))
            self.pattern(scope, name, "t" if typed else "v", typed or value)
            if cls is not None and typed and name.type == "identifier" and any(c.type in ("accessibility_modifier", "readonly", "override_modifier") for c in p.children):
                self.attribute(cls, self.text(name), "t", typed, scope)

    def on_lambda(self, node, scope):
        if node.id in self.seen:
            return None
        if scope < 0 and node.parent.type == "export_statement":                  # export default () => ...
            index = self.define(node, "default", "function", scope, outer=node.parent, body=node.child_by_field_name("body"))
            self.finish_function(node, index)
            return index
        self.params(node, scope)
        return None

    # -- names ---------------------------------------------------------------------------------
    def pattern(self, scope, node, kind, expr):
        """Binds a name, or every name in { a, b: c } and [a, b]."""
        if node is None:
            return
        if node.type == "identifier":
            self.set(scope, self.text(node), kind, expr)
        elif node.type == "object_pattern":
            whole = ("t", expr) if kind == "t" and expr else expr
            for p in node.named_children:
                if p.type == "shorthand_property_identifier_pattern":
                    self.set(scope, self.text(p), "v", ("a", whole, self.text(p)) if whole else None)
                elif p.type == "pair_pattern":
                    key, value = p.child_by_field_name("key"), p.child_by_field_name("value")
                    if value.type == "assignment_pattern":
                        value = value.child_by_field_name("left")
                    self.pattern(scope, value, "v", ("a", whole, self.text(key)) if whole and key.type == "property_identifier" else None)
                elif p.type == "object_assignment_pattern":
                    left = p.child_by_field_name("left")
                    self.set(scope, self.text(left), "v", ("a", whole, self.text(left)) if whole else None)
                elif p.type == "rest_pattern":
                    self.pattern(scope, self.inner(p), "?", None)
        elif node.type == "array_pattern":
            for p in node.named_children:
                self.pattern(scope, p.child_by_field_name("left") if p.type == "assignment_pattern" else p, "?", None)

    def on_for(self, node, scope):
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        if left is not None:
            of = any(c.type == "of" for c in node.children)
            self.pattern(scope, left, "e" if of else "?", self.ex(right) if of else None)

    def on_catch(self, node, scope):
        self.pattern(scope, node.child_by_field_name("parameter"), "?", None)

    def on_assign(self, node, scope):
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        if left is None or left.type != "member_expression":
            return None
        owner, name = left.child_by_field_name("object"), self.text(left.child_by_field_name("property"))
        if owner.type == "this":
            cls = self.class_of(scope)
            if cls is not None:
                self.attribute(cls, name, "v", self.ex(right), scope)
            return None
        if scope >= 0:
            return None
        if self.text(left) == "module.exports":
            if right.type == "call_expression" and self.ex(right.child_by_field_name("function")) == ("n", "require"):
                source = self.string_in(right.child_by_field_name("arguments"))
                if source:                                                        # module.exports = require('./lib')
                    self.f.imports.append(Import(-1, source, "module.exports", "default", 0, node.start_point[0] + 1, reexport=True))
            elif right.type == "object":
                for p in right.named_children:
                    if p.type == "shorthand_property_identifier":
                        self.set(-1, self.text(p), "v", ("n", self.text(p)))
                        self.f.uses.append(("export", self.text(p), node.start_point[0] + 1))
                    elif p.type == "pair" and self.ex(p.child_by_field_name("value")):
                        self.set(-1, self.text(p.child_by_field_name("key")), "v", self.ex(p.child_by_field_name("value")))
            elif self.ex(right):
                self.set(-1, "default", "v", self.ex(right))
            elif right.type in FUNCTIONS:
                return self.assigned(node, right, "default")
        elif self.text(owner) in ("exports", "module.exports"):
            if right.type in FUNCTIONS:
                return self.assigned(node, right, name)
            self.set(-1, name, "v", self.ex(right))
        return None

    def assigned(self, node, fn, name):
        outer = node.parent if node.parent.type == "expression_statement" else node
        index = self.define(node, name, "function", -1, outer=outer, body=fn.child_by_field_name("body"))
        self.seen.add(fn.id)
        self.f.uses.append(("export", name, node.start_point[0] + 1))
        self.finish_function(fn, index)
        return index

    # -- calls ---------------------------------------------------------------------------------
    def on_call(self, node, scope):
        fn = node.child_by_field_name("function")
        if fn is None or fn.type == "import":
            source = self.string_in(node.child_by_field_name("arguments"))
            if fn is not None and source:
                self.f.imports.append(Import(scope if scope >= 0 else -1, source, None, None, 0, node.start_point[0] + 1))
            return
        if fn.type == "super":
            self.call(node, scope, ("a", ("c", ("n", "super")), "constructor"))
            return
        callee = self.ex(fn)
        if callee == ("n", "require"):
            if node.parent.type not in ("variable_declarator", "assignment_expression"):
                source = self.string_in(node.child_by_field_name("arguments"))
                if source:
                    self.f.imports.append(Import(scope, source, None, None, 0, node.start_point[0] + 1))
            return
        self.call(node, scope, callee)

    def on_new(self, node, scope):
        self.call(node, scope, self.ex(node.child_by_field_name("constructor")))

    def on_jsx(self, node, scope):
        name = node.child_by_field_name("name")
        if name is not None and (name.type != "identifier" or self.text(name)[:1].isupper()):
            self.call(node, scope, self.ex(name))

    # -- imports -------------------------------------------------------------------------------
    def string_in(self, node):
        """The text of the first string in a node."""
        text = self.inner(node)
        if text is None or text.type != "string":
            return None
        return "".join(self.text(c) for c in text.named_children if c.type == "string_fragment")

    def required(self, name, value, scope):
        """const x = require('./x') and const { a, b: c } = require('./x')"""
        if value is None or value.type != "call_expression" or self.ex(value.child_by_field_name("function")) != ("n", "require"):
            return False
        source, line = self.string_in(value.child_by_field_name("arguments")), value.start_point[0] + 1
        if not source:
            return False
        if name.type == "identifier":
            self.f.imports.append(Import(scope, source, "module.exports", self.text(name), 0, line))
        elif name.type == "object_pattern":
            for p in name.named_children:
                if p.type == "shorthand_property_identifier_pattern":
                    self.f.imports.append(Import(scope, source, self.text(p), self.text(p), 0, line))
                elif p.type == "pair_pattern" and p.child_by_field_name("value").type == "identifier":
                    self.f.imports.append(Import(scope, source, self.text(p.child_by_field_name("key")), self.text(p.child_by_field_name("value")), 0, line))
        return True

    def source_of(self, node):
        source = node.child_by_field_name("source")
        return "".join(self.text(c) for c in source.named_children if c.type == "string_fragment") if source is not None else None

    def on_import(self, node, scope):
        module, line = self.source_of(node), node.start_point[0] + 1
        self.cuts[-1].append((node.start_byte, node.end_byte))
        clause = next((c for c in node.named_children if c.type == "import_clause"), None)
        if module is None:
            return
        add, typing = self.f.imports.append, any(c.type == "type" for c in node.children)
        if clause is None:
            add(Import(scope, module, None, None, 0, line))
            return
        for part in clause.named_children:
            if part.type == "identifier":
                add(Import(scope, module, "default", self.text(part), 0, line, typing))
            elif part.type == "namespace_import":
                add(Import(scope, module, None, self.text(self.inner(part)), 0, line, typing))
            elif part.type == "named_imports":
                for item in part.named_children:
                    if item.type == "import_specifier":
                        name, alias = item.child_by_field_name("name"), item.child_by_field_name("alias")
                        add(Import(scope, module, self.text(name), self.text(alias or name), 0, line, typing or any(c.type == "type" for c in item.children)))

    def on_export(self, node, scope):
        module, line = self.source_of(node), node.start_point[0] + 1
        clause = next((c for c in node.named_children if c.type in ("export_clause", "namespace_export")), None)
        typing = any(c.type == "type" for c in node.children)
        if module is not None:
            self.cuts[-1].append((node.start_byte, node.end_byte))
            if clause is None:
                self.f.imports.append(Import(scope, module, None, None, 0, line, typing, star=True, reexport=True))
            elif clause.type == "namespace_export":
                self.f.imports.append(Import(scope, module, None, self.text(self.inner(clause)), 0, line, typing, reexport=True))
        for item in clause.named_children if clause is not None and clause.type == "export_clause" else ():
            if item.type == "export_specifier":
                name, alias = self.text(item.child_by_field_name("name")), item.child_by_field_name("alias")
                known_as = self.text(alias) if alias is not None else name
                if module is not None:
                    self.f.imports.append(Import(scope, module, name, known_as, 0, line, typing, reexport=True))
                else:
                    self.f.uses.append(("export", name, line))
                    if known_as != name:
                        self.set(-1, known_as, "v", ("n", name))
        value = node.child_by_field_name("value")
        if value is not None and value.type not in FUNCTIONS and value.type != "class":
            self.set(-1, "default", "v", self.ex(value))
