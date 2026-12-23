"""C, C++ and CUDA adapter."""
from __future__ import annotations

import re

import tree_sitter_c
import tree_sitter_cpp
from tree_sitter import Language, Parser, Query

from ..facts import Facts, Import, one_line
from .base import OPENING, Reader, either, path_of
from .cpp_text import ALONE, BRACES, parse_closed, prepared

BOTH = """
    (preproc_include) @include
    (preproc_function_def) @template
    (preproc_def) @constant
    [(struct_specifier) (union_specifier) (enum_specifier)] @class
    (function_definition) @function
    (field_declaration) @field
    (declaration) @declaration
    (type_definition) @alias
    (call_expression) @call
    (comment) @comment
"""
CPP_ONLY = """
    (class_specifier) @class
    (namespace_definition) @namespace
    (namespace_alias_definition) @rename
    (using_declaration) @using
    (alias_declaration) @alias
    (for_range_loop) @range
    (lambda_expression) @lambda
    (catch_clause) @lambda
    (new_expression) @new
    (compound_literal_expression) @new
"""
C, CPP = Language(tree_sitter_c.language()), Language(tree_sitter_cpp.language())
GRAMMARS = {"c": (Parser(C), Query(C, BOTH)), "cpp": (Parser(CPP), Query(CPP, BOTH + CPP_ONLY))}

OPENS = re.compile(r"^(?:inline\s+)?namespace\s+([\w:]+)\s*\{")
CASTS = {"static_cast", "dynamic_cast", "reinterpret_cast", "const_cast", "dyn_cast", "cast", "dyn_cast_or_null", "cast_or_null", "bit_cast", "down_cast"}
MAKERS = {**dict.fromkeys(CASTS | {"any_cast", "get_if"}), "make_unique": "unique_ptr", "make_shared": "shared_ptr", "allocate_shared": "shared_ptr", "make_intrusive": "intrusive_ptr", "make_ref": "ref"}      # what they make, if it is a smart pointer
PASSED_ON = {"move", "forward", "ref", "cref", "as_const", "exchange"}
FORMS = {"class_specifier": "class", "struct_specifier": "struct", "union_specifier": "union", "enum_specifier": "enum"}
AROUND = {"pointer_declarator", "reference_declarator", "init_declarator", "array_declarator", "parenthesized_declarator", "attributed_declarator", "function_declarator"}


def within(outer, expr):
    """a::b<T>::c for outer = a and expr = b<T>::c."""
    if expr[0] == "n":
        return ("a", outer, expr[1])
    return (expr[0], within(outer, expr[1]), expr[2])


def parse(path: str, src: bytes, keep: bool = False) -> Facts:
    parser, query = GRAMMARS["c" if path.endswith(".c") else "cpp"]
    return CppReader(path, src, keep).read(parser, query)


class CppReader(Reader):
    LANG = "cpp"
    ORDER = {"namespace": 0, "alias": 1, "class": 2, "function": 1, "field": 2, "declaration": 2, "range": 2, "lambda": 3}

    def syntax_tree(self, parser: Parser):
        for m in ALONE.finditer(self.src):
            self.f.uses.append(("opened by", m[1].decode(), self.src.count(b"\n", 0, m.start(1)) + 1))
        root, self.f.error = parse_closed(parser, prepared(self.src, self.f.path.endswith(".c")))
        return root

    def start(self, root):
        self.spaces: list[tuple[int, int, str | None]] = []    # namespaces around the current place: (start, end, name), None without a name
        self.counted = root.has_error and self.count_spaces(root)
        self.types: dict[tuple[str, ...], int] = {}
        self.promised: set[tuple[str, str]] = set()            # classes that are named without being defined here

    # -- expressions ---------------------------------------------------------------------------
    def segments(self, node) -> list[str] | None:
        """a::b<T>::c as a list of names."""
        if node is None:
            return None
        kind = node.type
        if kind in ("identifier", "type_identifier", "namespace_identifier", "field_identifier", "statement_identifier"):
            return [self.text(node)]
        if kind == "qualified_identifier":
            scope, name = node.child_by_field_name("scope"), self.segments(node.child_by_field_name("name"))
            if any(c.is_missing for c in node.children):                          # void FOO f(): the grammar took it for FOO::f
                return name
            before = self.segments(scope) if scope is not None else []
            return None if name is None or before is None else before + name
        if kind in ("template_type", "template_function", "template_method"):
            return self.segments(node.child_by_field_name("name"))
        if kind in ("dependent_name", "dependent_type"):
            return self.segments(node.named_children[-1]) if node.named_child_count else None
        if kind == "nested_namespace_specifier":
            return [n for c in node.named_children for n in self.segments(c) or ()]
        if kind in ("destructor_name", "operator_name"):
            return ["".join(self.text(node).split()) if kind == "destructor_name" else " ".join(self.text(node).split())]
        return None

    def ex(self, node):
        if node is None:
            return None
        kind = node.type
        if kind == "identifier":
            return ("n", self.text(node))
        if kind == "this":
            return ("n", "this")
        if kind == "field_expression":
            name, owner = self.segments(node.child_by_field_name("field")), self.ex(node.child_by_field_name("argument"))
            if owner and self.text(node.child_by_field_name("operator")) == "->":
                owner = ("p", owner)
            return ("a", owner, name[-1]) if name else None
        if kind in ("qualified_identifier", "template_function"):
            names = self.segments(node)
            return path_of(names) if names else None
        if kind == "call_expression":
            fn, args = node.child_by_field_name("function"), node.child_by_field_name("arguments")
            names = self.segments(fn)
            given = self.given(fn)
            if names and names[-1] in MAKERS and given and given[0]:
                return ("t", ("g", ("n", MAKERS[names[-1]]), given[:1]) if MAKERS[names[-1]] else given[0])
            if names and names[-1] in PASSED_ON:
                return self.ex(self.inner(args))
            callee = self.ex(fn)
            return ("c", callee, given) if callee and any(given) else ("c", callee) if callee else None
        if kind in ("new_expression", "cast_expression", "compound_literal_expression"):
            typed = self.tx(node.child_by_field_name("type"))
            return ("t", typed) if typed else None
        if kind == "subscript_expression":
            value = self.ex(node.child_by_field_name("argument"))
            return ("i", value) if value else None
        if kind == "pointer_expression":
            value = self.ex(node.child_by_field_name("argument"))
            return ("p", value) if value and self.text(node.child_by_field_name("operator")) == "*" else value
        if kind in ("parenthesized_expression", "co_await_expression"):
            return self.ex(self.inner(node))
        if kind == "conditional_expression":
            return either([self.ex(node.child_by_field_name("consequence")), self.ex(node.child_by_field_name("alternative"))])
        return None

    @staticmethod
    def inner(node):
        return next((c for c in node.named_children if c.type != "comment"), None) if node is not None else None

    def given(self, fn) -> tuple:
        """The types in make<A, B>(..)."""
        while fn is not None and fn.type in ("qualified_identifier", "field_expression"):
            fn = fn.child_by_field_name("name" if fn.type == "qualified_identifier" else "field")
        args = fn.child_by_field_name("arguments") if fn is not None and fn.type in ("template_function", "template_method") else None
        return tuple(self.tx(a) for a in args.named_children if a.type != "comment") if args is not None else ()

    def tx(self, node):
        if node is None:
            return None
        kind = node.type
        if kind in ("type_identifier", "identifier", "namespace_identifier"):
            return ("n", self.text(node))
        if kind == "type_descriptor":
            return self.tx(node.child_by_field_name("type"))
        if kind == "template_type":
            base, args = self.tx(node.child_by_field_name("name")), node.child_by_field_name("arguments")
            return ("g", base, tuple(self.tx(a) for a in args.named_children if a.type != "comment") if args is not None else ()) if base else None
        if kind == "qualified_identifier":
            around = None if any(c.is_missing for c in node.children) else node.child_by_field_name("scope")
            outer, inner = self.tx(around), self.tx(node.child_by_field_name("name"))
            return inner if around is None or inner is None else within(outer, inner) if outer else None
        if kind in FORMS:
            return self.tx(node.child_by_field_name("name"))
        if kind == "dependent_type":
            return self.tx(self.inner(node))
        if kind == "decltype":
            return ("v", self.ex(self.inner(node)))
        return None

    # -- declarators ---------------------------------------------------------------------------
    def declared(self, node):
        """(name, function_declarator when it declares a function, whether it is an array, whether it is a pointer or reference)"""
        fn, array, pointer = None, False, False
        while node is not None and node.type in AROUND:
            kind = node.type
            if kind == "function_declarator":
                fn = node
            elif kind == "array_declarator":
                array = True
            elif kind in ("pointer_declarator", "reference_declarator"):
                pointer = True
            elif kind == "parenthesized_declarator" and fn is not None:         # void (*callback)(int)
                fn = None
                node = self.inner(node)
                return (*self.declared(node)[:1], None, False, True) if node is not None else (None, None, False, False)
            node = node.child_by_field_name("declarator") or next((c for c in reversed(node.named_children) if c.type != "comment"), None)
        return node, fn, array, pointer

    def around(self, node) -> list[str | None]:
        at = node.start_byte
        while self.spaces and not self.counted and self.spaces[-1][1] <= at:
            self.spaces.pop()
        return [name for start, end, name in self.spaces if start <= at < end]

    def space(self, node) -> str:
        return "::".join(filter(None, self.around(node)))

    def count_spaces(self, root) -> bool:
        """Namespaces by their braces, for a file that the parser could not follow to the end."""
        spaces, opened, extra = [], [], 0
        branches = []                                                             # of every #if: what was open before, and after its first branch
        for m in BRACES.finditer(self.clean):
            word = m["directive"]
            if word:
                if word.startswith(b"if"):
                    branches.append((list(opened), []))
                elif branches and word.startswith((b"el", b"endif")):
                    before, after = branches[-1]
                    for n in set(opened if after else ()) - {None, *before}:
                        spaces[n] = (spaces[n][0], m.start(), spaces[n][2])
                    after.append(opened)
                    opened = list(before)
                    if word == b"endif":                                          # the text goes on as if only the first branch were there
                        opened = branches.pop()[1][0]
            elif m["opens"]:
                opened.append(len(spaces))
                inline = self.clean[max(0, m.start() - 20): m.start()].rstrip().endswith(b"inline")
                spaces.append((m.start(), len(self.clean), "" if inline else m["name"] and m["name"].decode()))
            elif m[0] == b"{":
                opened.append(None)
            elif m[0] != b"}":
                continue
            elif opened:
                n = opened.pop()
                if n is not None:
                    spaces[n] = (spaces[n][0], m.end(), spaces[n][2])
            else:
                extra += 1
        lost = any(c.type == "namespace" for n in (root, *(c for c in root.children if c.is_error)) for c in n.children)
        if not spaces or (opened or extra) and not lost:                          # the braces do not add up either
            return False
        self.spaces = spaces
        for start, _, name in spaces:
            if name:
                full = "::".join(n for a, b, n in spaces if a <= start < b and n)
                self.f.uses.append(("namespace", full, self.src.count(b"\n", 0, start) + 1))
        return True

    def add(self, node, name, kind, scope, **more) -> int:
        index = self.define(node, name, kind, scope, **more)
        around = self.around(node)
        self.f.defs[index].space = "::".join(filter(None, around))
        if kind == "function" and scope < 0:
            if any(c.type == "storage_class_specifier" and self.text(c) == "static" for c in node.children):
                self.f.defs[index].marks = ("static",)
            elif None in around:                                                  # namespace { .. }: for this file alone
                self.f.uses.append(("private", str(index), node.start_point[0] + 1))
        return index

    @staticmethod
    def wrapped(node):
        """The template, typedef or statement a definition is part of."""
        while node.parent is not None and node.parent.type in ("template_declaration", "type_definition", "alias_declaration"):
            node = node.parent
        return node

    # -- definitions ---------------------------------------------------------------------------
    def on_namespace(self, node, scope):
        if self.counted:
            return
        self.around(node)
        names = self.segments(node.child_by_field_name("name"))
        inline = any(c.type == "inline" for c in node.children)
        self.spaces.append((node.start_byte, node.end_byte, "" if inline else "::".join(names) if names else None))
        if names and not inline:
            self.f.uses.append(("namespace", self.space(node), node.start_point[0] + 1))

    @staticmethod
    def is_whole(node) -> bool:
        """`struct foo x;` needs the definition of foo, while its name is enough for `struct foo;` and `struct foo *x;`."""
        around = node.parent
        if around.type == "type_definition":
            return False
        shapes = around.children_by_field_name("declarator")
        if not shapes:
            return around.type in ("type_descriptor", "parameter_declaration")
        shapes = [d.child_by_field_name("declarator") or d if d.type == "init_declarator" else d for d in shapes]
        return any(d.type in ("identifier", "field_identifier", "array_declarator") for d in shapes)

    def on_class(self, node, scope):
        body, label = node.child_by_field_name("body"), node.child_by_field_name("name")
        if body is None:
            if label is not None and label.type == "type_identifier":
                use = ("whole" if self.is_whole(node) else "promise", self.text(label))
                if use not in self.promised:
                    self.promised.add(use)
                    self.f.uses.append((*use, node.start_point[0] + 1))
            return None
        outer = self.wrapped(node)
        if label is None and outer.type == "type_definition":                     # typedef struct { .. } name;
            label = self.declared(outer.child_by_field_name("declarator"))[0]
        if label is None:
            return None                                                           # its fields belong to what surrounds it
        if self.sealed(scope):
            self.set(scope, self.text(label), "?", None)
            return None
        form = FORMS[node.type]
        names = self.segments(label) or [self.text(label)]
        name = one_line(self.src[label.start_byte:label.end_byte], 120) if label.type == "template_type" else names[-1]
        head = bytes(self.clean[outer.start_byte:body.start_byte])
        index = self.add(node, name, "class", scope, outer=outer, body=body, form=form, sig=one_line(OPENING.sub(b"", head)))
        around = self.path_to(scope) if scope >= 0 else tuple(self.space(node).split("::")) if self.space(node) else ()
        self.types[(*around, *names)] = index
        self.parameters_of_template(outer, index)
        d = self.f.defs[index]
        if form == "enum":
            scoped = any(c.type in ("class", "struct") for c in node.children)
            for item in body.named_children:
                if item.type == "enumerator":
                    word = self.text(item.child_by_field_name("name"))
                    self.attribute(index, word, "t", ("n", name), scope if scope >= 0 else index)
                    if not scoped:
                        self.set(scope, word, "t", ("n", name))
            return index
        for clause in node.named_children:
            if clause.type == "base_class_clause":
                for part in clause.named_children:
                    typed = self.tx(part) if part.type in ("type_identifier", "qualified_identifier", "template_type", "dependent_type") else None
                    if typed:
                        d.bases.append(typed)
                        d.base_text.append(one_line(self.src[part.start_byte:part.end_byte], 200))
        return index

    def path_to(self, index) -> tuple[str, ...]:
        names = []
        while index >= 0:
            names.insert(0, self.f.defs[index].name)
            top, index = index, self.f.defs[index].parent
        return (*[n for n in self.f.defs[top].space.split("::") if n], *names)

    def parameters_of_template(self, outer, scope):
        while outer is not None and outer.type == "template_declaration":
            for n, p in enumerate(c for c in outer.child_by_field_name("parameters").named_children if c.type != "comment"):
                name = p.child_by_field_name("name") or next((c for c in p.named_children if c.type == "type_identifier"), None)
                if name is not None and "type" in p.type:
                    self.set(scope, self.text(name), "T", (n,))
            outer = next((c for c in outer.named_children if c.type == "template_declaration"), None)

    def on_function(self, node, scope):
        label, fn, _, _ = self.declared(node.child_by_field_name("declarator"))
        if self.sealed(scope) or label is None:
            return None
        body = node.child_by_field_name("body")
        outer = self.wrapped(node)
        names = [" ".join(self.text(label).split("(")[0].split())] if label.type == "operator_cast" else self.segments(label)
        if not names:
            return None
        if fn is None and label.type != "operator_cast":
            return None
        typed = node.child_by_field_name("type")
        if typed is None and scope < 0 and len(names) == 1 and names[0].isupper() and fn is not None:      # TEST(Suite, Name) { .. }
            names = [one_line(self.src[label.start_byte:fn.end_byte], 120)]
        within = None
        if len(names) > 1 and scope < 0:
            within, scope = scope, self.owner(node, names[:-1])
        end = body.start_byte if body is not None else node.end_byte
        inits = next((c for c in node.named_children if c.type == "field_initializer_list"), None)
        head = bytes(self.clean[outer.start_byte: inits.start_byte if inits is not None else end])
        index = self.add(node, names[-1], "method" if scope >= 0 else "function", scope, outer=outer, body=body, sig=one_line(OPENING.sub(b"", head)), within=within)
        d = self.f.defs[index]
        if inits is not None:
            self.bodies[index].insert(0, (inits.start_byte, inits.end_byte))
        self.finish_function(node, fn, index, typed, outer)
        return index

    def finish_function(self, node, fn, index, typed, outer):
        d = self.f.defs[index]
        d.returns = self.tx(typed)
        if fn is not None:
            trailing = next((c for c in fn.named_children if c.type == "trailing_return_type"), None)
            if trailing is not None:
                d.returns = self.tx(self.inner(trailing))
            self.params(fn.child_by_field_name("parameters"), index)
        self.parameters_of_template(outer, index)
        if d.parent >= 0:
            self.set(index, "this", "s", None)

    def owner(self, node, names) -> int:
        """The class a method written outside of it belongs to: the class itself when it is in this file, else a stand-in."""
        around = [n for n in self.space(node).split("::") if n]
        for n in range(len(around), -1, -1):
            index = self.types.get((*around[:n], *names))
            if index is not None:
                return index
        key = ("", *around, *names)
        index = self.types.get(key)
        if index is None:
            index = self.types[key] = self.add(node, ".".join(names), "class", -1, form="part", sig="::".join(names))
            self.f.defs[index].returns = path_of(names)
            self.cuts[-1].pop()
        return index

    def params(self, node, scope):
        for p in node.named_children if node is not None else ():
            if p.type in ("parameter_declaration", "optional_parameter_declaration"):
                label, _, array, _ = self.declared(p.child_by_field_name("declarator"))
                if label is not None and label.type == "identifier":
                    self.set(scope, self.text(label), "t", self.of(p, array))

    def of(self, node, array=False):
        """The type a declaration gives."""
        typed = self.tx(node.child_by_field_name("type"))
        return ("g", ("n", "[]"), (typed,)) if array and typed else typed

    def on_template(self, node, scope):
        """#define SQUARE(x) .."""
        name = self.text(node.child_by_field_name("name"))
        head = node.child_by_field_name("parameters")
        value = node.child_by_field_name("value")
        if self.sealed(scope):
            self.skip_to = node.end_byte
            return
        index = self.add(node, name, "function", -1, body=value, form="macro", sig=one_line(bytes(self.clean[node.start_byte:head.end_byte])), within=scope)
        self.f.defs[index].space = ""
        self.skip_to = node.end_byte

    def on_constant(self, node, scope):
        """#define FOO_BEGIN_NAMESPACE namespace foo {, and #define FOO_NAMESPACE foo"""
        name, value = self.text(node.child_by_field_name("name")), node.child_by_field_name("value")
        words = self.text(value).strip() if value is not None else ""
        opens = OPENS.match(words)
        if opens:
            self.f.uses.append(("opens", f"{name} {opens[1]}", node.start_point[0] + 1))
        elif "NAMESPACE" in name and re.fullmatch(r"[A-Za-z_][\w:]*", words):
            self.f.uses.append(("means", f"{name} {words}", node.start_point[0] + 1))

    # -- declarations --------------------------------------------------------------------------
    def on_field(self, node, scope):
        if scope < 0 or self.f.defs[scope].kind != "class":
            return
        for declarator in node.children_by_field_name("declarator"):
            self.member(node, declarator, scope)

    def member(self, node, declarator, scope):
        label, fn, array, _ = self.declared(declarator)
        names = [" ".join(self.text(label).split("(")[0].split())] if label is not None and label.type == "operator_cast" else self.segments(label)
        if not names or len(names) > 1:
            return
        if fn is not None or label.type == "operator_cast":
            before = node.prev_sibling                                            # its type may be in there, if the grammar gave up on that
            cut = before is not None and (before.is_error or before.child_count > 0 and before.children[-1].is_missing)
            plain = node.child_by_field_name("type") is None and label.type == "identifier" and not cut
            if not plain or names[0] == self.f.defs[scope].name.split("<")[0]:    # BIT(flag); is a macro, X(int); the constructor of X
                self.prototype(node, names[0], fn, "method", scope)
        else:
            self.attribute(scope, names[0], "t", self.of(node, array), scope)

    def prototype(self, node, name, fn, kind, scope):
        """A function without its code: the code is somewhere else."""
        outer = self.wrapped(node)
        index = self.add(node, name, kind, scope, outer=outer, form="declaration", sig=one_line(OPENING.sub(b"", bytes(self.clean[outer.start_byte:node.end_byte]))))
        self.finish_function(node, fn, index, node.child_by_field_name("type"), outer)

    def on_declaration(self, node, scope):
        if scope < 0 and self.is_local(node):                                     # in a function whose head could not be read
            return
        inside = self.sealed(scope)
        typed = node.child_by_field_name("type")
        for declarator in node.children_by_field_name("declarator"):
            if not inside and scope >= 0:
                self.member(node, declarator, scope)
                continue
            label, fn, array, pointer = self.declared(declarator)
            if label is None:
                continue
            if label.type == "structured_binding_declarator":
                self.parts_of(label, scope, "v", self.ex(declarator.child_by_field_name("value")))
                continue
            names = self.segments(label)
            if not names or len(names) > 1:
                continue
            if fn is not None and not inside:
                self.prototype(node, names[0], fn, "function", scope)
                continue
            kind = self.of(node, array)
            value = declarator.child_by_field_name("value") if declarator.type == "init_declarator" else node.child_by_field_name("value")
            if kind:
                self.set(scope, names[0], "t", kind)
                made = value is None or value.type in ("argument_list", "initializer_list")
                if inside and made and not pointer and typed.type not in ("primitive_type", "sized_type_specifier"):
                    self.call(node, scope, kind if kind[0] == "g" and kind[1] != ("n", "[]") else ("g", kind[2][0] if kind[0] == "g" else kind, ()))
            else:
                self.set(scope, names[0], "v", self.ex(value))

    def parts_of(self, label, scope, kind, expr):
        """auto [a, b] = expr;"""
        for n, part in enumerate(label.named_children):
            self.set(scope, self.text(part), "B" if expr else "?", (n, kind, expr) if expr else None)

    @staticmethod
    def is_local(node) -> bool:
        while node is not None and node.type not in ("compound_statement", "namespace_definition", "field_declaration_list"):
            node = node.parent
        return node is not None and node.type == "compound_statement"

    def on_alias(self, node, scope):
        """using Name = Type; and typedef Type Name;"""
        if node.type == "alias_declaration":
            label, typed = node.child_by_field_name("name"), self.tx(node.child_by_field_name("type"))
        else:
            inner = node.child_by_field_name("type")
            label = self.declared(node.child_by_field_name("declarator"))[0]
            if inner is not None and inner.type in FORMS and inner.child_by_field_name("name") is None:
                return                                                            # the definition takes this name
            typed = self.tx(inner)
        if label is None:
            return
        name = self.text(label)
        if scope >= 0:
            self.set(scope, name, "v", typed[1] if typed and typed[0] == "g" else typed)
            if typed:
                self.set(scope, name, "A", typed)
            return
        if typed == ("n", name):                                                  # typedef struct node node;
            return
        outer = self.wrapped(node)
        inner = node.child_by_field_name("type")
        body = inner.child_by_field_name("body") if node.type == "type_definition" and inner is not None else None
        sig = f"typedef {typed[1]} {name}" if body is not None and typed else one_line(OPENING.sub(b"", bytes(self.clean[outer.start_byte:outer.end_byte])))
        index = self.add(node, name, "class", -1, outer=outer, form="type", sig=sig)
        self.parameters_of_template(outer, index)
        if body is not None:
            self.cuts[-1].pop()
        if typed:
            self.f.defs[index].bases.append(typed)

    def on_rename(self, node, scope):
        """namespace fs = std::filesystem;"""
        name, target = node.child_by_field_name("name"), self.segments(self.inner_last(node))
        if name is not None and target:
            self.set(scope, self.text(name), "v", path_of(target))

    @staticmethod
    def inner_last(node):
        return node.named_children[-1] if node.named_child_count else None

    def on_using(self, node, scope):
        names = self.segments(self.inner_last(node))
        if not names:
            return
        if any(c.type == "namespace" for c in node.children):
            self.f.uses.append(("using", "::".join(names), node.start_point[0] + 1))
        elif len(names) > 1:
            self.set(scope, names[-1], "v", path_of(names))

    def on_range(self, node, scope):
        label, _, _, _ = self.declared(node.child_by_field_name("declarator"))
        if label is None:
            return
        if label.type == "structured_binding_declarator":
            self.parts_of(label, scope, "e", self.ex(node.child_by_field_name("right")))
        elif label.type == "identifier":
            typed = self.of(node)
            self.set(scope, self.text(label), "t" if typed else "e", typed or self.ex(node.child_by_field_name("right")))

    def on_lambda(self, node, scope):
        fn = node.child_by_field_name("declarator")
        self.params(node.child_by_field_name("parameters") if fn is None else fn.child_by_field_name("parameters"), scope)

    # -- links ---------------------------------------------------------------------------------
    def on_include(self, node, scope):
        path = node.child_by_field_name("path")
        if path is not None and path.type in ("string_literal", "system_lib_string"):
            text = self.text(path)
            self.f.imports.append(Import(-1, text[1:-1], None, None, int(text[0] == '"'), node.start_point[0] + 1))
        self.cuts[scope].append((node.start_byte, node.end_byte))

    def on_call(self, node, scope):
        fn = node.child_by_field_name("function")
        names = self.segments(fn)
        if names and names[-1] in CASTS or fn.type == "primitive_type":
            return
        if names and names[-1] in MAKERS:
            typed = next(iter(self.given(fn)), None)
            if typed:
                self.call(node, scope, typed if typed[0] == "g" else ("g", typed, ()))
                return
        self.call(node, scope, self.ex(fn))

    def on_new(self, node, scope):
        typed = self.tx(node.child_by_field_name("type"))
        if typed:
            self.call(node, scope, typed if typed[0] == "g" else ("g", typed, ()))
