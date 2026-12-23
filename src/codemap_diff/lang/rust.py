"""Rust adapter."""
from __future__ import annotations

import re

import tree_sitter_rust
from tree_sitter import Language, Parser, Query

from ..facts import Facts, Import, one_line
from ..link import WRAPPERS
from .base import Reader, path_of

LANGUAGE = Language(tree_sitter_rust.language())
PARSER = Parser(LANGUAGE)
QUERY = Query(
    LANGUAGE,
    """
    (mod_item) @module
    [(struct_item) (enum_item) (union_item) (trait_item) (type_item)] @class
    (impl_item) @impl
    [(function_item) (function_signature_item)] @function
    (macro_definition) @template
    (use_declaration) @use
    (extern_crate_declaration) @extern
    [(const_item) (static_item)] @const
    (let_declaration) @let
    (let_condition) @let
    (match_arm) @arm
    (for_expression) @for
    (closure_expression) @lambda
    (call_expression) @call
    (struct_expression) @struct
    (macro_invocation) @macro
    [(scoped_identifier) (scoped_type_identifier)] @path
    [(line_comment) (block_comment)] @comment
    """,
)
TYPES = {"struct_item": "struct", "enum_item": "enum", "union_item": "union", "trait_item": "trait", "type_item": "type"}
MODULE = "mod"                      # `mod x;` is kept as an import of this name: it says where a file belongs
STD_MACROS = frozenset(
    "println print eprintln eprint format write writeln vec panic assert assert_eq assert_ne debug_assert debug_assert_eq debug_assert_ne "
    "unreachable todo unimplemented matches concat stringify env option_env include include_str include_bytes cfg line file column module_path "
    "compile_error dbg format_args thread_local".split()
)
PRELUDE = frozenset({"Some", "Ok", "Err", "drop", "Box"})
TESTS = re.compile(r"cfg\((all\()?test\b")
PATH_ATTRIBUTE = re.compile(r'path\s*=\s*"([^"]+)"')


def parse(path: str, src: bytes, keep: bool = False) -> Facts:
    return RustReader(path, src, keep).read(PARSER, QUERY)


class Span:
    """A node together with the attributes written above it."""

    def __init__(self, first, node):
        self.start_byte, self.start_point, self.prev_sibling = first.start_byte, first.start_point, first.prev_sibling
        self.end_byte, self.end_point = node.end_byte, node.end_point


class RustReader(Reader):
    LANG = "rust"
    ORDER = {"module": 0, "class": 1, "impl": 1, "function": 1, "let": 2, "arm": 2, "for": 2, "lambda": 3, "macro": 4}

    # -- expressions ---------------------------------------------------------------------------
    def segments(self, node) -> list[str] | None:
        """a::b::C as a list of names."""
        kind = node.type
        if kind in ("identifier", "type_identifier", "crate", "super", "self", "metavariable"):
            return [self.text(node)]
        if kind in ("scoped_identifier", "scoped_type_identifier"):
            path = node.child_by_field_name("path")
            before = self.segments(path) if path is not None else []
            return None if before is None else [*before, self.text(node.child_by_field_name("name"))]
        if kind in ("generic_type", "generic_type_with_turbofish", "qualified_type"):
            return self.segments(node.child_by_field_name("type"))
        if kind in ("bracketed_type", "reference_type"):
            return self.segments(node.named_children[-1]) if node.named_child_count else None
        return None

    def path(self, names):
        """An expression for a path, seen from the module this place is in."""
        if not names:
            return None
        around = []                                            # inline modules, the innermost last
        scope = self.here
        while scope >= 0:
            if self.f.defs[scope].form == "module":
                around.insert(0, self.f.defs[scope].name)
            scope = self.f.defs[scope].parent
        up = 0
        while up < len(names) and names[up] == "super":
            up += 1
        if up:
            left = len(around) - up
            head = path_of(around[:left]) if left > 0 else ("n", "self::") if left == 0 else ("n", "super::" * -left)
        elif names[0] == "self" and len(names) > 1:
            up, head = 1, path_of(around) if around else ("n", "self::")
        else:
            up, head = 1, ("n", names[0])
        for name in names[up:]:
            head = ("a", head, name)
        return head

    def ex(self, node):
        if node is None:
            return None
        kind = node.type
        if kind in ("identifier", "self"):
            return ("n", self.text(node))
        if kind == "field_expression":
            return ("a", self.ex(node.child_by_field_name("value")), self.text(node.child_by_field_name("field")))
        if kind == "scoped_identifier":
            return self.path(self.segments(node))
        if kind == "call_expression":
            fn = node.child_by_field_name("function")
            names = self.segments(fn) if fn.type in ("identifier", "scoped_identifier") else None
            if names and (names[-1] in ("Some", "Ok") or names[-1] == "new" and len(names) > 1 and names[-2] in WRAPPERS):
                return self.ex(self.inner(node.child_by_field_name("arguments")))      # Arc::new(x) holds x
            callee = self.ex(fn)
            return ("c", callee) if callee else None
        if kind in ("generic_function",):
            return self.ex(node.child_by_field_name("function"))
        if kind in ("try_expression", "await_expression", "reference_expression", "parenthesized_expression", "unary_expression"):
            return self.ex(node.child_by_field_name("value") or self.inner(node))
        if kind == "index_expression":
            value = self.ex(self.inner(node))
            return ("i", value) if value else None
        if kind == "struct_expression":
            typed = self.tx(node.child_by_field_name("name"))
            return ("t", typed) if typed else None
        if kind == "type_cast_expression":
            typed = self.tx(node.child_by_field_name("type"))
            return ("t", typed) if typed else None
        return None

    @staticmethod
    def inner(node):
        return next((c for c in node.named_children if "comment" not in c.type and c.type != "mutable_specifier"), None) if node is not None else None

    def tx(self, node):
        if node is None:
            return None
        kind = node.type
        if kind in ("type_identifier", "identifier"):
            return ("n", self.text(node))
        if kind in ("scoped_type_identifier", "scoped_identifier", "qualified_type", "bracketed_type"):
            return self.path(self.segments(node))
        if kind in ("generic_type", "generic_type_with_turbofish"):
            args = node.child_by_field_name("type_arguments")
            base = self.tx(node.child_by_field_name("type"))
            kids = [self.tx(a) for a in args.named_children if a.type not in ("lifetime", "type_binding")] if args is not None else []
            return ("g", base, tuple(kids)) if base else None
        if kind in ("reference_type", "pointer_type"):
            return self.tx(node.child_by_field_name("type"))
        if kind in ("dynamic_type", "abstract_type"):
            return self.tx(node.child_by_field_name("trait"))
        if kind in ("bounded_type", "removed_trait_bound", "higher_ranked_trait_bound"):
            return self.tx(self.inner(node))
        if kind == "array_type":
            return ("g", ("n", "[]"), (self.tx(node.child_by_field_name("element")),))
        return None

    # -- definitions ---------------------------------------------------------------------------
    def file_doc(self, root) -> str:
        lines = [self.text(c) for c in root.children[:12] if "comment" in c.type and self.text(c)[:3] in ("//!", "/*!")]
        return self.first_line("\n".join(lines))

    def start(self, root):
        """Modules and types come first: an impl block may stand above its type."""
        self.known: dict[int, int] = {}
        self.types: dict[tuple[int, str], int] = {}
        self.inline: list = []
        self.here = -1
        self.items(root, -1)

    def items(self, block, scope):
        for node in block.named_children:
            if node.type == "mod_item":
                body = node.child_by_field_name("body")
                if body is not None:
                    outer, marks = self.attributes(node)
                    tests = any(TESTS.search(m) for m in marks)
                    index = self.define(node, self.text(node.child_by_field_name("name")), "class", scope, outer=outer, body=body, marks=marks, form="tests" if tests else "module")
                    self.known[node.start_byte] = index
                    if not tests:
                        self.items(body, index)
            elif node.type in TYPES:
                self.type(node, scope)

    def attributes(self, node):
        """(the node with its attributes, the attributes as written)"""
        first, marks, prev = node, [], node.prev_sibling
        while prev is not None and (prev.type == "attribute_item" or "comment" in prev.type and prev.end_point[0] >= first.start_point[0] - 1 and self.above(prev)):
            if prev.type == "attribute_item":
                first = prev
                marks.append(one_line(bytes(self.clean[prev.start_byte:prev.end_byte]), 200))
            prev = prev.prev_sibling
        return (Span(first, node) if first is not node else node), marks[::-1]

    @staticmethod
    def above(comment):
        """Whether an attribute stands above this comment, which then does not end the list."""
        prev = comment.prev_sibling
        while prev is not None and "comment" in prev.type:
            prev = prev.prev_sibling
        return prev is not None and prev.type == "attribute_item"

    def type(self, node, scope):
        name, body = self.text(node.child_by_field_name("name")), node.child_by_field_name("body")
        outer, marks = self.attributes(node)
        head_end = body.end_byte if body is not None and body.type == "ordered_field_declaration_list" else None      # struct Pair(A, B);
        index = self.define(node, name, "class", scope, outer=outer, body=body, head_end=head_end, marks=marks, form=TYPES[node.type])
        self.known[node.start_byte] = index
        self.types.setdefault((scope, name), index)
        self.set(index, "Self", "S", None)
        self.here = index
        self.generics(node, index)
        d = self.f.defs[index]
        if node.type == "trait_item":
            for bound in self.bounds(node):
                self.extend(d, bound)
        elif node.type == "type_item":
            self.extend(d, node.child_by_field_name("type"))
        elif body is None:
            pass
        elif node.type == "enum_item":
            for variant in body.named_children:
                if variant.type == "enum_variant":
                    word, holds = self.text(variant.child_by_field_name("name")), variant.child_by_field_name("body")
                    self.attribute(index, word, "t", ("n", "Self"), index)
                    for i, typed in enumerate(holds.children_by_field_name("type") if holds is not None else ()):
                        self.attribute(index, f"{word}.{i}", "t", self.tx(typed), index)
        elif body.type == "ordered_field_declaration_list":
            for i, typed in enumerate(body.children_by_field_name("type")):
                self.attribute(index, str(i), "t", self.tx(typed), index)
        else:
            for field in body.named_children:
                if field.type == "field_declaration":
                    self.attribute(index, self.text(field.child_by_field_name("name")), "t", self.tx(field.child_by_field_name("type")), index)
        self.here = -1
        return index

    def bounds(self, node):
        found = node.child_by_field_name("bounds")
        return [b for b in found.named_children if b.type != "lifetime"] if found is not None else []

    def extend(self, d, node):
        typed = self.tx(node)
        if typed:
            d.bases.append(typed)
            d.base_text.append(one_line(self.src[node.start_byte:node.end_byte], 200))

    def generics(self, node, scope):
        """fn run<T: Shape>(x: T): x is a Shape."""
        params = node.child_by_field_name("type_parameters")
        for p in params.named_children if params is not None else ():
            if p.type == "type_parameter":
                self.bounded(scope, p.child_by_field_name("name"), p)
        where = next((c for c in node.named_children if c.type == "where_clause"), None)
        for p in where.named_children if where is not None else ():
            if p.type == "where_predicate" and p.child_by_field_name("left").type == "type_identifier":
                self.bounded(scope, p.child_by_field_name("left"), p)

    def bounded(self, scope, name, node):
        for bound in self.bounds(node):
            typed = self.tx(bound)
            if typed:
                self.set(scope, self.text(name), "v", typed[1] if typed[0] == "g" else typed)

    def on_module(self, node, scope):
        index = self.known.get(node.start_byte)
        if index is not None and self.f.defs[index].form == "tests":
            self.skip_to = node.end_byte
        elif index is None and node.child_by_field_name("body") is None:              # mod x;
            name = self.text(node.child_by_field_name("name"))
            outer, marks = self.attributes(node)
            place = next((m[1] for m in map(PATH_ATTRIBUTE.search, marks) if m), "")
            self.f.imports.append(Import(scope, f"{MODULE} {place}".strip(), name, name, 0, node.start_point[0] + 1))
            self.cuts[scope].append((outer.start_byte, outer.end_byte))
        return index

    def on_class(self, node, scope):
        index = self.known.get(node.start_byte)
        if index is None and self.sealed(scope):
            self.set(scope, self.text(node.child_by_field_name("name")), "?", None)
        return index

    def on_impl(self, node, scope):
        """The methods of an impl block belong to its type, wherever the type is defined."""
        if self.sealed(scope):
            return None
        self.here = scope
        hint = node.child_by_field_name("type")
        typed = self.tx(hint)
        base = typed[1] if typed and typed[0] == "g" else typed
        index = self.types.get((scope, base[1])) if base and base[0] == "n" else None
        if index is None:
            name = base[-1] if base else one_line(self.src[hint.start_byte:hint.end_byte], 60)
            index = self.types.get((scope, "impl", name))
            if index is None:
                index = self.types[(scope, "impl", name)] = self.define(node, name, "class", scope, form="part", sig=f"impl {name}")
                self.f.defs[index].returns = base
                self.set(index, "Self", "v", base)
        self.bodies[index].append((node.start_byte, node.end_byte))
        self.cuts[scope].append((node.start_byte, node.end_byte))
        self.here = index
        self.generics(node, index)
        trait = node.child_by_field_name("trait")
        if trait is not None and not any(c.type == "!" for c in node.children):
            self.extend(self.f.defs[index], trait)
        return index

    def on_function(self, node, scope):
        name = self.text(node.child_by_field_name("name"))
        if self.sealed(scope):
            self.set(scope, name, "?", None)
            return None
        outer, marks = self.attributes(node)
        method = scope >= 0 and self.f.defs[scope].form != "module"
        index = self.define(node, name, "method" if method else "function", scope, outer=outer, body=node.child_by_field_name("body"), marks=marks)
        self.here = index
        self.f.defs[index].returns = self.tx(node.child_by_field_name("return_type"))
        self.generics(node, index)
        for p in node.child_by_field_name("parameters").named_children:
            if p.type == "self_parameter":
                self.set(index, "self", "s", None)
            elif p.type == "parameter":
                self.pattern(index, p.child_by_field_name("pattern"), "t", self.tx(p.child_by_field_name("type")))
        return index

    def on_template(self, node, scope):
        """macro_rules!"""
        name = self.text(node.child_by_field_name("name")) + "!"
        if self.sealed(scope):
            self.set(scope, name, "?", None)
            return
        outer, marks = self.attributes(node)
        index = self.define(node, name, "function", scope, outer=outer, marks=marks, sig=f"macro_rules! {name[:-1]}", form="macro")
        self.bodies[index].append((node.start_byte, node.end_byte))
        self.skip_to = node.end_byte

    # -- names ---------------------------------------------------------------------------------
    def pattern(self, scope, node, kind="?", expr=None):
        """Binds every name in a pattern. (kind, expr) says what is matched, as far as it is known."""
        if node is None:
            return
        what = node.type
        if what in ("identifier", "shorthand_field_identifier"):
            name = self.text(node)
            if name[:1].islower() or name[:1] == "_" and len(name) > 1:
                self.set(scope, name, kind, expr)
        elif what in ("mut_pattern", "ref_pattern", "reference_pattern", "match_pattern"):
            self.pattern(scope, self.inner(node), kind, expr)
        elif what == "captured_pattern":
            for part in node.named_children:
                self.pattern(scope, part, kind, expr)
        elif what == "or_pattern":
            for part in node.named_children:
                self.pattern(scope, part, kind, expr)
        elif what == "tuple_struct_pattern":
            typed = node.child_by_field_name("type")
            names = self.segments(typed) or ("",)
            parts = [p for p in node.named_children if p != typed]
            for i, part in enumerate(parts):
                if names[-1] in ("Some", "Ok"):
                    self.pattern(scope, part, kind, expr)
                elif len(names) > 1 and parts[0].type != "remaining_field_pattern":              # Kind::A(x)
                    self.pattern(scope, part, "v", ("a", ("t", self.path(names[:-1])), f"{names[-1]}.{i}"))
                else:
                    self.pattern(scope, part)
        elif what == "struct_pattern":
            typed = self.tx(node.child_by_field_name("type"))
            for part in node.named_children:
                if part.type == "field_pattern":
                    name, inner = part.child_by_field_name("name"), part.child_by_field_name("pattern")
                    value = ("a", ("t", typed), self.text(name)) if typed else None
                    self.pattern(scope, inner if inner is not None else name, "v", value)
        elif what in ("tuple_pattern", "slice_pattern"):
            for part in node.named_children:
                self.pattern(scope, part)

    def on_let(self, node, scope):
        """let x: T = v, and also if let Some(x) = v"""
        typed = self.tx(node.child_by_field_name("type"))
        value = None if typed else self.ex(node.child_by_field_name("value"))
        self.pattern(scope, node.child_by_field_name("pattern"), "t" if typed else "v", typed or value)

    def on_arm(self, node, scope):
        up = node.parent.parent if node.parent is not None else None
        value = self.ex(up.child_by_field_name("value")) if up is not None and up.type == "match_expression" else None
        self.pattern(scope, node.child_by_field_name("pattern"), "v", value)

    def on_for(self, node, scope):
        self.pattern(scope, node.child_by_field_name("pattern"), "e", self.ex(node.child_by_field_name("value")))

    def on_lambda(self, node, scope):
        for p in node.child_by_field_name("parameters").named_children:
            if p.type == "parameter":
                self.pattern(scope, p.child_by_field_name("pattern"), "t", self.tx(p.child_by_field_name("type")))
            else:
                self.pattern(scope, p)

    def on_const(self, node, scope):
        name, typed = self.text(node.child_by_field_name("name")), self.tx(node.child_by_field_name("type"))
        if scope >= 0 and self.f.defs[scope].kind == "class" and self.f.defs[scope].form != "module":
            self.attribute(scope, name, "t", typed, scope)
        else:
            self.set(scope, name, "t", typed)

    # -- links ---------------------------------------------------------------------------------
    def on_use(self, node, scope):
        line = node.start_point[0] + 1
        self.skip_to = node.end_byte
        self.cuts[scope].append((node.start_byte, node.end_byte))
        public = any(c.type == "visibility_modifier" for c in node.children)
        for names, alias, star in self.tree(node.child_by_field_name("argument"), []):
            if star:
                self.f.imports.append(Import(scope, "::".join(names), None, None, 0, line, star=True, reexport=public))
            elif names:
                self.f.imports.append(Import(scope, "::".join(names[:-1]), names[-1], None if alias == "_" else alias or names[-1], 0, line, reexport=public))

    def tree(self, node, before):
        """(path, alias, everything) for every name a use declaration brings in."""
        kind = node.type if node is not None else ""
        if kind == "use_as_clause":
            yield [*before, *(self.segments(node.child_by_field_name("path")) or ())], self.text(node.child_by_field_name("alias")), False
        elif kind == "use_list":
            for part in node.named_children:
                yield from self.tree(part, before)
        elif kind == "scoped_use_list":
            path = node.child_by_field_name("path")
            yield from self.tree(node.child_by_field_name("list"), [*before, *(self.segments(path) or () if path is not None else ())])
        elif kind == "use_wildcard":
            path = self.inner(node)
            yield [*before, *(self.segments(path) or () if path is not None else ())], None, True
        elif kind == "self" and before:                                          # use a::b::{self}
            yield before, None, False
        elif kind and "comment" not in kind:
            names = self.segments(node)
            if names:
                yield [*before, *names], None, False

    def on_extern(self, node, scope):
        name, alias = self.text(node.child_by_field_name("name")), node.child_by_field_name("alias")
        self.f.imports.append(Import(scope, "", name, self.text(alias) if alias is not None else name, 0, node.start_point[0] + 1))
        self.cuts[scope].append((node.start_byte, node.end_byte))

    def on_path(self, node, scope):
        """crate::config::load() needs another file without a use declaration."""
        self.skip_path = max(getattr(self, "skip_path", 0), 0)
        if node.start_byte < self.skip_path:
            return
        self.skip_path = node.end_byte
        names = self.segments(node)
        if names and len(names) > 1:
            self.inline.append((scope, names, node.start_point[0] + 1, False))

    def finish(self, root):
        """Paths written out in the code count as imports, unless a use declaration already brings their first name in."""
        given = {imp.alias for imp in self.f.imports if imp.alias and not imp.module.startswith(MODULE)}
        seen = set()
        for scope, names, line, guess in self.inline:
            head = names[0]
            if head[:1].isupper() or head in given or head in ("std", "core", "alloc") or (scope, *names) in seen:
                continue
            seen.add((scope, *names))
            self.f.imports.append(Import(scope, "::".join(names[:-1]), names[-1], None, int(guess), line))

    def on_call(self, node, scope):
        self.here = scope
        fn = node.child_by_field_name("function")
        if fn.type == "identifier" and self.text(fn) in PRELUDE:
            return
        self.call(node, scope, self.ex(fn))

    def on_struct(self, node, scope):
        """Foo { .. } makes a Foo."""
        self.here = scope
        typed = self.tx(node.child_by_field_name("name"))
        self.call(node, scope, typed[1] if typed and typed[0] == "g" else typed)

    def on_macro(self, node, scope):
        self.here = scope
        names = self.segments(node.child_by_field_name("macro"))
        if names and not (len(names) == 1 and names[0] in STD_MACROS):
            self.call(node, scope, self.path([*names[:-1], names[-1] + "!"]))
        for part in node.children:
            if part.type == "token_tree":
                self.tokens(part, scope)

    def tokens(self, tree, scope):
        """What a macro is given is not parsed, but calls in it can still be told from the order of the words."""
        expr, names, joint, angles = None, [], "", 0                              # names: the path that expr is, while it is no more than one

        def end():
            if len(names) > 1:
                self.inline.append((scope, names, line, True))

        line = tree.start_point[0] + 1
        for c in tree.children:
            kind = c.type
            if angles or joint == "::" and kind == "<":                          # Vec::<u8>::new()
                angles += (kind == "<") - (kind == ">") - 2 * (kind == ">>")
                continue
            if kind in ("identifier", "self", "crate", "super"):
                word = self.text(c)
                if joint == "." or joint and expr and not names:
                    end()
                    expr, names = ("a", expr, word), []
                else:
                    names = [*names, word] if joint else [word]
                    expr, line = self.path(names), c.start_point[0] + 1
                joint = ""
            elif kind == "::" or kind == "." and expr:
                joint = kind
            elif kind == "!" and names and not joint and names[-1] not in STD_MACROS:          # one macro in another
                end()
                expr, names = self.path([*names[:-1], names[-1] + "!"]), []
            elif kind == "token_tree":
                end()
                bang = expr is not None and str(expr[-1]).endswith("!")
                called = expr and (bang or c.children[0].type == "(" and expr[-1] not in PRELUDE)
                if called:
                    self.call(c, scope, expr)
                expr, names, joint = ("c", expr) if called and not bang else None, [], ""
                self.tokens(c, scope)
            elif kind != "?":
                end()
                expr, names, joint = None, [], ""
        end()
