"""Links the facts of single files into one graph: who imports, extends and calls whom.

Only links that can be justified from the code are made. A call whose receiver is unknown is
counted as unresolved instead of being matched by name, so an edge in the result means
"this name leads there" ("exact") or "the declared or assigned type leads there" ("inferred").

Values used while following names:

    ("M", path)              a file seen as a module
    ("P", dir)               a directory seen as a package
    ("X", name)              something outside the repository
    ("D", path, i)           a definition: the class or function itself
    ("I", path, i)           an instance of a class, known from a type or an assignment
    ("s", path, i)           the receiver inside its own class (self, this)
    ("U", path, i)           super() inside a class
    ("C", kind, expr, path, scope)   a container; kind and expr describe its elements
    ("G", owner, name, types)  an instance of the C++ template `name`; owner is ("I", ..) when it is defined here, else None
    ("K", container, name)   a method of a container
    ("?",)                   a name that exists but about which nothing is known
"""
from __future__ import annotations

import re
from collections import defaultdict

from .facts import Def, Facts

UNKNOWN = ("?",)
LISTS = {
    "list", "List", "Sequence", "MutableSequence", "Iterable", "Iterator", "Collection", "set", "Set", "frozenset", "FrozenSet",
    "AbstractSet", "MutableSet", "tuple", "Tuple", "deque", "Deque", "AsyncIterator", "AsyncIterable", "AsyncGenerator", "Generator",
    "Queue", "Array", "ReadonlyArray", "ReadonlySet", "Vec", "VecDeque", "HashSet", "BTreeSet", "vector", "array", "span", "ArrayRef",
    "SmallVector", "SmallVectorImpl", "[]", "ArrayList", "LinkedList", "Stream", "ModuleList", "chan", "ContextVar",
    "unordered_set", "multiset", "unordered_multiset", "forward_list", "initializer_list", "queue", "stack", "priority_queue",
}
MAPS = {
    "dict", "Dict", "Mapping", "MutableMapping", "defaultdict", "OrderedDict", "Map", "ReadonlyMap", "WeakMap", "Record", "HashMap", "BTreeMap",
    "map", "unordered_map", "multimap", "unordered_multimap", "DenseMap", "StringMap", "TreeMap", "LinkedHashMap", "ConcurrentHashMap", "WeakValueDictionary", "ModuleDict", "IndexMap",
}
WRAPPERS = {
    "Promise", "PromiseLike", "Readonly", "Partial", "Required", "NonNullable", "Option", "Box", "Arc", "Rc", "RefCell", "Cell", "Mutex",
    "RwLock", "Result", "Pin", "Cow", "unique_ptr", "shared_ptr", "weak_ptr", "optional", "reference_wrapper", "Optional", "CompletableFuture",
    "Coroutine", "ref", "RefObject", "MutableRefObject", "OwningOpRef", "MutexGuard", "Weak", "OnceCell", "OnceLock", "Lazy", "LazyLock", "LazyCell", "atomic",
}
TAKE_ONE = {
    "get", "pop", "popleft", "popitem", "setdefault", "at", "first", "last", "find", "shift", "peek", "top", "front", "back", "poll", "next", "unwrap",
    "expect", "get_mut", "entry", "or_insert", "or_insert_with", "or_default", "pop_front", "pop_back", "first_mut", "last_mut", "iter_mut_next",
}
SAME = {"values", "copy", "filter", "slice", "sort", "reverse", "iter", "iter_mut", "into_iter", "values_mut", "clone", "to_vec", "as_ref", "as_mut", "rev", "stream", "collect"}
HOLDERS = LISTS | MAPS | WRAPPERS | {"pair"}
OPEN = {"namespace", "module"}
PAIR = ("first", "second")
POINTER = re.compile(r"ptr|ref$|pointer", re.I)          # scoped_refptr, QPointer: templates from elsewhere that act like a pointer


class Linker:
    def __init__(self, facts: dict[str, Facts], files, rules, configs=None):
        """`files` is every path in the repository; `rules` maps a language to its import rules."""
        self.facts = facts
        self.files = files
        self.configs = configs or {}
        present = {f.lang for f in facts.values()}
        self.rules = {lang: make(self) for lang, make in rules.items() if lang in present}
        self.ids: dict[str, list[str]] = {}
        self.top: dict[str, dict[str, int]] = {}
        self.members: dict[tuple[str, int], dict[str, int]] = defaultdict(dict)
        self.makers: dict[tuple[str, int], int] = {}      # constructors: no name leads to them
        self.imported: dict[str, dict[tuple[int, str], list]] = {}
        self.stars: dict[str, list] = {}
        self.parts: dict[tuple[str, int], list] = {}      # one type written in several places
        self._mro: dict = {}
        self._parameters: dict = {}
        self._memo: dict = {}
        self._busy: set = set()
        self._asked: set = set()
        for path, f in facts.items():
            ids, top = [], {}
            rule = self.rules[f.lang]
            for i, d in enumerate(f.defs):
                if d.parent < 0:
                    ids.append(f"{path}::{d.name}")
                    if d.form != "part":             # the name means the type itself, wherever it is
                        top[d.name] = i
                else:
                    ids.append(f"{ids[d.parent]}.{d.name}")
                    if not rule.constructors or d.name != f.defs[d.parent].name:
                        members = self.members[(path, d.parent)]
                        if d.name not in members or rule.replaces(f.defs[d.parent], d, f.defs[members[d.name]]):
                            members[d.name] = i
                    elif d.form != "declaration":
                        self.makers[(path, d.parent)] = i
            self.ids[path], self.top[path] = ids, top
            named, stars = defaultdict(list), []
            for imp in f.imports:
                if imp.star:
                    stars.append(imp)
                elif imp.alias:
                    named[(imp.scope, imp.alias)].append(imp)
            self.imported[path], self.stars[path] = named, stars
        for rule in self.rules.values():
            rule.prepare()

    def join(self, groups):
        """Says that definitions belong to one type: a Go type and its methods in other files, a C++ class and its .cpp file.

        Each group lists (is only a part, path, definition).
        """
        for group in groups:
            if len(group) > 1:
                whole = [(path, i) for _, path, i in sorted(group)]
                for one in whole:
                    self.parts[one] = [other for other in whole if other != one]

    # -- names ----------------------------------------------------------------
    def rule(self, path):
        return self.rules[self.facts[path].lang]

    def name(self, path, scope, name):
        """What `name` means at this place, or None when it is defined nowhere in sight."""
        f = self.facts[path]
        rule = self.rules[f.lang]
        named = self.imported[path]
        inner, start = True, scope
        while scope >= 0:
            d = f.defs[scope]
            opened = d.form in OPEN                  # a block that only holds definitions
            if d.kind != "class" or inner or opened or rule.class_scope_visible:
                hit = f.binds.get((scope, name))
                if hit:
                    return self.first(path, scope, hit) or UNKNOWN
                for imp in named.get((scope, name), ()):
                    value = self.binding(path, imp)
                    if value:
                        return value
                if d.kind == "class":
                    if opened or rule.implicit_this or inner and rule.body_sees_members:
                        found = self.class_member(path, scope, name)
                        if found:
                            return found
            inner = False
            scope = d.parent
        return rule.outer_name(path, start, name)

    def module_name(self, path, name, seen=None):
        """A name at the top level of a file, following re-exports."""
        key, asked = (path, name), None
        if key in self._memo:
            return self._memo[key]
        if seen is None:
            seen, asked = set(), self.ask(path, name)
            if not asked:
                return None
        elif key in seen:
            return None
        seen.add(key)
        try:
            value = self._module_name(path, name, seen)
        finally:
            self._asked.discard(asked)
        if len(seen) == 1 or value:
            self._memo[key] = value
        return value

    def ask(self, *question):
        """Marks a question as being answered, or gives None when it leads back to itself and would never end.

        That is so for `const node: node = make()`, for `x = b.x` in a.py with `x = a.x` in b.py, and for
        `auto size(T x) -> decltype(size(x.all))`. A question may well come up again on the way to its answer, and mostly that ends
        by itself, because `_busy` and `_mro` stop loops too. It cannot end when neither has grown since the last time.
        """
        asked = (*question, len(self._busy), len(self._mro))
        if asked in self._asked:
            return None
        self._asked.add(asked)
        return asked

    def _module_name(self, path, name, seen):
        i = self.top[path].get(name)
        if i is not None:
            return ("D", path, i)
        f = self.facts[path]
        known = False
        for imp in self.imported[path].get((-1, name), ()):
            known = True
            value = self.binding(path, imp, seen)
            if value:
                return value
        hit = f.binds.get((-1, name))
        if hit:
            return self.first(path, -1, hit) or UNKNOWN
        for imp in self.stars[path]:
            target = self.binding(path, imp, seen)
            if target and target[0] == "M" and target[1] in self.facts:
                value = self.module_name(target[1], name, seen)
            else:                                    # a package, or a class whose members are all imported
                value = self.member(target, name) if target and target[0] in "PD" else None
            if value:
                return value
        value = self.rules[f.lang].beyond(path, name, seen)
        return value or (UNKNOWN if known else None)

    def binding(self, path, imp, seen=None):
        return self.rules[self.facts[path].lang].importing(path, imp, seen)

    def first(self, path, scope, binds):
        """The first binding that leads somewhere."""
        fallback = None
        for kind, expr in binds:
            if kind == "s" or kind == "S":
                d = self.facts[path].defs[scope]
                owner = scope if d.kind == "class" else d.parent
                return ("s" if kind == "s" else "D", path, owner)
            if kind in "?TA":
                fallback = UNKNOWN if kind != "A" else fallback
                continue
            value = self.bound(path, scope, kind, expr)
            if value and value != UNKNOWN:
                return value
            fallback = UNKNOWN
        return fallback

    def namesakes(self, path, scope, variable, member):
        """One function may use a name for several variables. This gives those that have such a member."""
        f, points = self.facts[path], variable[0] == "p"
        name = variable[1][1] if points and variable[1][0] == "n" else variable[1] if variable[0] == "n" else None
        while scope >= 0 and (scope, name) not in f.binds:
            scope = f.defs[scope].parent
        for kind, expr in f.binds.get((scope, name), ()) if scope >= 0 else ():
            owner = self.bound(path, scope, kind, expr) if kind in "tve" else None
            for one in (self.pointed(owner), owner) if points else (owner,):
                value = self.member(one, member, call=True) if one and one[0] in "IG" else None
                if value and value[0] == "D":
                    yield one, value

    def bound(self, path, scope, kind, expr):
        if kind == "t":
            return self.instance(path, scope, expr)
        if kind == "B":
            whole = self.bound(path, scope, *expr[1:])
            return self.member(whole, PAIR[expr[0]]) if whole and whole[0] == "G" and expr[0] < 2 else None
        value = self.value(path, scope, expr)
        if kind == "e" and value and value[0] == "D":            # for color in Color
            return ("I", *value[1:]) if self.facts[value[1]].defs[value[2]].kind == "class" else None
        return self.element(value) if kind == "e" else value

    # -- expressions ----------------------------------------------------------
    def value(self, path, scope, expr):
        if expr is None:
            return None
        tag = expr[0]
        if tag == "n":
            key = (path, scope, expr[1])
            if key in self._memo:
                return self._memo[key]
            if key in self._busy:                    # x = x.next, and the like
                return None
            self._busy.add(key)
            try:
                value = self._memo[key] = self.name(path, scope, expr[1])
            finally:
                self._busy.discard(key)
            return value
        if tag == "a":
            return self.reach(path, scope, expr)[1]
        if tag == "p":
            return self.pointed(self.value(path, scope, expr[1]))
        if tag == "c":
            if expr[1] == ("n", "super"):
                cls = self.enclosing_class(path, scope)
                return ("U", path, cls) if cls is not None else None
            made = self.called(path, scope, expr[1])
            if len(expr) == 2:
                return self.result(made)
            known = self.result(made, self.at(path, scope, expr[2]))
            if known or made and made[0] not in "XK?" or not expr[1]:
                return known
            whole = expr[1][-1] in HOLDERS                            # std::vector<Foo>(3) makes just that, std::get<Foo>(x) gives a Foo
            return self.instance(path, scope, ("g", *expr[1:]) if whole else expr[2][0])
        if tag == "i":
            value = self.value(path, scope, expr[1])
            return value if value and value[0] == "D" and self.rule(path).typed_by_brackets else self.element(value, "__getitem__")
        if tag == "o":
            for option in expr[1]:
                value = self.value(path, scope, option)
                if value and value != UNKNOWN:
                    return value
            return None
        if tag == "t":
            return self.instance(path, scope, expr[1])
        if tag == "l":
            return ("C", "v", expr[1], path, scope)
        if tag == "g":
            return self.as_type(path, scope, self.value(path, scope, expr[1]))
        if tag == "@":
            return self.value(*expr[2:], expr[1])
        return None

    def reach(self, path, scope, expr, call=False):
        """What x.name or x->name is, after what x is."""
        points = expr[1] and expr[1][0] == "p"
        whole = self.value(path, scope, expr[1][1] if points else expr[1])         # only once: a second time doubles the work with every ->
        owner = self.pointed(whole) if points else whole
        value = self.member(owner, expr[2], call) if owner else None
        if points and (not value or value[0] == "K"):                              # x may be a plain pointer to a smart one
            other = self.member(whole, expr[2], call) if whole and whole != owner else None
            if other and other[0] != "K":
                return whole, other
        return owner, value

    def called(self, path, scope, expr):
        """What a call reaches."""
        rule = self.rules[self.facts[path].lang]
        if expr is None or expr[0] not in ("n", "a") or not rule.methods_apart:
            return self.value(path, scope, expr)
        if expr[0] == "a":
            owner = self.value(path, scope, expr[1])
            return self.member(owner, expr[2], call=True) if owner else None
        name = expr[1]
        if not rule.implicit_this:
            value = self.value(path, scope, expr)
            if not value or value[0] not in "DX":    # let config = config(..)
                value = self.module_name(path, name) or value
            return value
        while scope >= 0:                            # a method of a class around this place, or an imported one
            if self.facts[path].defs[scope].kind == "class":
                found = self.class_member(path, scope, name, call=True)
                if found:
                    return found
            scope = self.facts[path].defs[scope].parent
        return self.module_name(path, name)

    def instance(self, path, scope, expr):
        """The value of something declared with this type."""
        if expr is None:
            return None
        tag = expr[0]
        if tag == "v":
            return self.value(path, scope, expr[1])
        if tag == "o":
            for option in expr[1]:
                value = self.instance(path, scope, option)
                if value and value != UNKNOWN:
                    return value
            return None
        if tag == "@":
            return self.instance(*expr[2:], expr[1])
        if self.rule(path).pointers:
            return self.template(path, scope, expr) if tag == "g" else self.renamed(path, scope, expr) or self.made(self.type_name(path, scope, expr))
        if tag == "g":
            last, args = expr[1][-1], expr[2]
            if last in ("type", "Type"):
                return self.value(path, scope, args[0]) if args else None
            if last in LISTS or last in MAPS:
                if not self.defined_here(self.value(path, scope, expr[1]), last):
                    at = 1 if last in MAPS else 0
                    return ("C", "t", args[at], path, scope) if len(args) > at and args[at] else None
            if last in WRAPPERS:
                if not self.defined_here(self.value(path, scope, expr[1]), last):
                    return self.instance(path, scope, args[-1] if last == "Coroutine" else args[0]) if args and args[0] else None
            return self.instance(path, scope, expr[1])
        value = self.type_name(path, scope, expr)
        if value and value[0] == "D" and self.facts[value[1]].defs[value[2]].kind == "class":
            return ("I", value[1], value[2])
        return value if value and value[0] in "IC" else None

    def declared(self, path, scope, expr):
        """The same for a type that stands somewhere else, such as what a function returns: that may lead back to here."""
        asked = self.ask(path, scope, expr)
        try:
            return self.instance(path, scope, expr) if asked else None
        finally:
            self._asked.discard(asked)

    # C++ templates
    def at(self, path, scope, types):
        """Types that go to another place, together with the place where they mean what they say."""
        return tuple(t and (t if t[0] == "@" else ("@", t, path, scope)) for t in types)

    def template(self, path, scope, expr):
        """An object of the type X<A, B>."""
        name, types, value = expr[1][-1], self.at(path, scope, expr[2]), self.type_name(path, scope, expr[1])
        if value and value[0] == "D":
            return self.made(value, types)
        if name in LISTS or name in MAPS:
            return self.held(("G", None, name, types))
        return ("G", None, name, types) if any(types) else None

    def made(self, value, types=()):
        """An object of a class, or of what a short name of a type stands for."""
        if not value or value[0] != "D":
            return value if value and value[0] in "ICG" else None
        _, path, i = value
        d = self.facts[path].defs[i]
        if d.kind != "class":
            return None
        if d.form == "type" and d.bases and value not in self._busy:
            self._busy.add(value)
            try:
                known = self.instance(path, i, filled(d.bases[0], self.given(path, i, types)))
            finally:
                self._busy.discard(value)
            if known and known[0] in "CG":
                return known
        return ("G", ("I", path, i), d.name, types) if any(types) else ("I", path, i)

    def renamed(self, path, scope, expr):
        """An object of a type with a short name that a class or a function gives it: using Ptr = std::shared_ptr<Foo>;"""
        f, types = self.facts[path], ()
        if expr[0] == "n":
            while scope >= 0 and (scope, expr[1]) not in f.binds:
                scope = f.defs[scope].parent
            places = [(path, scope)]
        elif expr[0] == "a" and expr[1]:
            if expr[1][0] == "g":
                if expr[2] in ("iterator", "const_iterator", "reverse_iterator", "value_type"):       # std::vector<Foo>::iterator
                    held = self.instance(path, scope, expr[1])
                    if held and held[0] == "C":
                        return self.element(held)
                types = self.at(path, scope, expr[1][2])
            owner = self.type_name(path, scope, expr[1])
            places = self.mro(*owner[1:]) if owner and owner[0] == "D" and self.facts[owner[1]].defs[owner[2]].kind == "class" else ()
        else:
            return None
        for p, k in places:                                            # a class and its bases: the types are given to the first one
            for kind, typed in self.facts[p].binds.get((k, expr[-1]), ()) if k >= 0 else ():
                if kind == "A" and typed != expr and (p, k, typed) not in self._busy:
                    self._busy.add((p, k, typed))
                    try:
                        return self.instance(p, k, filled(typed, self.given(p, k, types)))
                    finally:
                        self._busy.discard((p, k, typed))
        return None

    def given(self, path, i, types) -> dict:
        """What the parameters of a template stand for, by their names."""
        if not types:
            return {}
        if path not in self._parameters:
            known = self._parameters[path] = defaultdict(dict)
            for (scope, name), binds in self.facts[path].binds.items():
                if binds[0][0] == "T":
                    known[scope][name] = binds[0][1][0]
        return {name: types[n] for name, n in self._parameters[path].get(i, {}).items() if n < len(types) and types[n]}

    def held(self, value):
        """What an instance of a template holds, going by what templates with its name usually do."""
        _, _, name, types = value
        if name in MAPS:
            return ("C", "m", types[:2], "", -1) if any(types[:2]) else None
        held = types[0] if types else None
        if held and name in LISTS:
            return ("C", "t", held, *held[2:])
        return self.declared(*held[2:], held[1]) if held else None

    def through(self, value, name, types=()):
        """What a method of an instance of a template gives."""
        _, owner, _, own = value
        found = self.class_member(owner[1], owner[2], name) if owner else None
        if not found or found[0] != "D":
            return None
        _, path, i = found
        parent = self.facts[path].defs[i].parent
        names = {}
        if (path, parent) == owner[1:] or (path, parent) in self.parts.get(owner[1:], ()):
            names = {**self.given(path, i, own), **self.given(owner[1], owner[2], own)}
        known = self.result(found, types, names)
        return known if known != UNKNOWN else None

    def pointed(self, value):
        """What * and -> of a C++ value lead to. For a plain pointer that is the thing itself."""
        if not value or value[0] not in "IG":
            return value
        whole = value if value[0] == "G" else ("G", value, "", ())
        known = self.through(whole, "operator->")
        if known:
            return known
        return self.held(whole) if whole[2] in WRAPPERS or POINTER.search(whole[2]) else value

    def defined_here(self, value, name):
        """Whether a type is one of this repository, and not just a short way to write a common one: type Result<T> = io::Result<T>"""
        if not value or value[0] != "D":
            return False
        d = self.facts[value[1]].defs[value[2]]
        base = d.bases[0] if d.form == "type" and d.bases else None
        return not base or (base[1] if base[0] == "g" else base)[-1] != name

    def type_name(self, path, scope, expr):
        """A name in type position. A class body or parameter of the same name does not hide a type."""
        value = self.value(path, scope, expr)
        if expr[0] == "@":
            return self.type_name(*expr[2:], expr[1])
        if value is None or value == UNKNOWN or value[0] in "IsCG":
            if expr[0] == "n":
                return self.rule(path).outer_name(path, scope, expr[1])
            if expr[0] == "a" and expr[1] and expr[1][0] == "n":             # def draw(box: box.Box)
                owner = self.type_name(path, scope, expr[1])
                return self.member(owner, expr[2]) if owner and owner[0] in "MPX" else value
        return self.as_type(path, scope, value)

    def as_type(self, path, scope, value):
        """The type where a name means both: struct stat, and the function stat()."""
        if value and value[0] == "D" and self.facts[value[1]].defs[value[2]].kind != "class":
            return self.rule(path).type_beside(path, scope, value) or value
        return value

    def element(self, value, how="__iter__"):
        """One of the things a value holds. `how` is the method that Python would ask first."""
        if value and value[0] == "C" and value not in self._busy:      # x = [x[0]] leads back to itself
            _, kind, expr, path, scope = value
            if kind == "m":                                            # the pairs in a C++ map, or what is at a key
                pair = ("G", None, "pair", expr)
                return self.member(pair, "second") if how == "__getitem__" else pair
            self._busy.add(value)
            try:
                return self.bound(path, scope, kind, expr)
            finally:
                self._busy.discard(value)
        if value and value[0] in "Is" and value not in self._busy:
            self._busy.add(value)
            try:
                for hook in sorted(self.rule(value[1]).each_hooks, key=lambda h: h != how):
                    found = self.class_member(value[1], value[2], hook)
                    if found and found[0] == "D":
                        given = self.result(found)
                        return self.element(given) if hook == "__iter__" else given
                if self.rule(value[1]).pointers:
                    found = self.class_member(value[1], value[2], "operator[]")
                    return self.result(found) if found and found[0] == "D" else value if how == "__getitem__" else None
                return self.field(value[1], value[2], "[]")          # a type that is a list of its own
            finally:
                self._busy.discard(value)
        if value and value[0] == "G":
            _, owner, name, _ = value
            known = self.through(value, "operator[]")
            if known or owner and name not in HOLDERS:
                return known
            held = self.held(value)
            return self.element(held) if held and held[0] == "C" else held
        return None

    def member(self, value, name, call=False):
        tag = value[0]
        if tag == "M":
            return self.module_name(value[1], name) if value[1] in self.facts else None
        if tag == "P":
            return self.rules_of_package(value).package_member(value, name)
        if tag == "X":
            return ("X", f"{value[1]}.{name}")
        if tag == "C":
            return ("K", value, name)
        if tag == "G":
            if value[2] == "pair" and name in PAIR:
                part = value[3][PAIR.index(name)] if len(value[3]) > PAIR.index(name) else None
                return self.declared(*part[2:], part[1]) if part else None
            found = self.member(value[1], name, call) if value[1] else None
            if found and found[0] != "K" and (call or found[0] != "D" or self.facts[found[1]].defs[found[2]].kind == "class"):
                return found
            return ("K", value, name)
        if tag in "DIsU":
            _, path, i = value
            if self.facts[path].defs[i].kind != "class":
                other = self.rules[self.facts[path].lang].namesake(value)
                return self.member(other, name, call) if other else None
            found = self.class_member(path, i, name, skip=tag == "U", call=call)
            if not found and self.facts[path].defs[i].form in OPEN:
                return self.brought_in(path, i, name)
            if not found and tag in "Is" and name in self.rules[self.facts[path].lang].handed_on:
                return ("K", value, name)
            if found and found[0] == "D" and tag != "D":
                target = self.facts[found[1]].defs[found[2]]
                if target.kind == "method" and any(m.endswith("property") or m == "get" for m in target.marks):
                    return self.declared(found[1], target.parent, target.returns) if target.returns else UNKNOWN
            return found
        return None

    def brought_in(self, path, i, name):
        """What a block that holds definitions takes from elsewhere."""
        key = (path, i, name, "import")
        if key in self._busy:
            return None
        self._busy.add(key)
        try:
            return next(filter(None, (self.binding(path, imp) for imp in self.imported[path].get((i, name), ()))), None)
        finally:
            self._busy.discard(key)

    def rules_of_package(self, value):
        return self.rules[value[2]]

    def class_member(self, path, i, name, skip=False, call=False):
        """A method, inner class or field of a class. `skip` leaves out the class itself, for super."""
        apart = self.rules[self.facts[path].lang].methods_apart
        order = self.mro(path, i)
        for p, k in order[1:] if skip else order:
            j = self.members.get((p, k), {}).get(name)
            if j is not None and (call or not apart or self.facts[p].defs[j].kind != "method"):
                return ("D", *self.code_of(p, j))
        return self.field(path, i, name, skip)

    def code_of(self, path, i):
        """Where the code of a declared C or C++ function stands; other definitions stand for themselves."""
        d = self.facts[path].defs[i]
        if d.form != "declaration":
            return path, i
        if d.parent < 0:
            return self.rules[self.facts[path].lang].implementation(path, i)
        for q, m in self.parts.get((path, d.parent), ()):
            n = self.members.get((q, m), {}).get(d.name, self.makers.get((q, m)) if d.name == self.facts[path].defs[d.parent].name else None)
            if n is not None and self.facts[q].defs[n].form != "declaration":
                return q, n
        return path, i

    def field(self, path, i, name, skip=False):
        """What a field of a class holds, or None when there is no such field."""
        order = self.mro(path, i)
        for p, k in order[1:] if skip else order:
            attrs = self.facts[p].attrs.get((k, name))
            if attrs is not None:
                key = (p, k, name, "attr")
                if key in self._memo:
                    return self._memo[key] or UNKNOWN
                if key in self._busy:
                    return UNKNOWN
                self._busy.add(key)
                try:
                    value = None
                    for kind, expr, scope in attrs:
                        value = self.bound(p, scope, kind, expr)
                        if value and value != UNKNOWN:
                            break
                    self._memo[key] = value
                finally:
                    self._busy.discard(key)
                return value or UNKNOWN
        return None

    def mro(self, path, i):
        key = (path, i)
        known = self._mro.get(key)
        if known is None:
            self._mro[key] = [key]                   # stops a class that extends itself
            known = [key, *self.parts.get(key, ())]
            for part in list(known):
                for base in self.bases(*part):
                    for entry in self.mro(*base):
                        if entry not in known:
                            known.append(entry)
            self._mro[key] = known
        return known

    def bases(self, path, i):
        d = self.facts[path].defs[i]
        out, scope = [], i if self.rule(path).spaces else d.parent
        for expr in d.bases:
            if expr[0] == "g" and expr[1][-1] in WRAPPERS and expr[2] and expr[2][0]:
                own = self.defined_here(self.type_name(path, scope, expr[1]), expr[1][-1])
                expr = expr if own else expr[2][0]                            # type Shared = Arc<Foo>
            value = self.type_name(path, scope, expr[1] if expr[0] == "g" else expr)
            if value and value[0] == "D" and self.facts[value[1]].defs[value[2]].kind == "class" and (value[1], value[2]) != (path, i):
                out.append((value[1], value[2]))
        return out

    def enclosing_class(self, path, scope):
        defs = self.facts[path].defs
        while scope >= 0:
            if defs[scope].kind == "class":
                return scope
            scope = defs[scope].parent
        return None

    def result(self, value, types=(), names=None):
        """What calling this value gives. `types` and `names` say what the parameters of a C++ template stand for."""
        if not value:
            return None
        tag = value[0]
        if tag == "D":
            _, path, i = value
            d = self.facts[path].defs[i]
            if d.kind == "class":
                return self.made(value, types) if self.rule(path).pointers else ("I", path, i)
            if d.returns:
                if d.returns == ("n", "Self") and d.parent >= 0:
                    return ("I", path, d.parent)
                returns = filled(d.returns, {**(names or {}), **self.given(path, i, types)}) if names or types else d.returns
                return self.declared(path, i if self.rule(path).spaces else d.parent, returns)
            return None
        if tag == "K":
            _, box, name = value
            if box[0] == "G":
                _, owner, kind, _ = box
                known = self.through(box, name, types)
                if known or owner and kind not in HOLDERS:
                    return known
                box = self.held(box)
                if not box or box[0] != "C":
                    return box if name in self.rules["cpp"].handed_on else None
            if box[0] != "C":                        # shared.lock() still gives what is shared
                return box
            if name in TAKE_ONE:
                return self.element(box, "__getitem__" if name == "at" else "__iter__")
            return box if name in SAME else None
        if tag == "I" and self.facts[value[1]].defs[value[2]].form == "enum":
            return value                             # Kind::A(x) is a Kind
        return None

    # -- edges ----------------------------------------------------------------
    def callee(self, path, scope, expr):
        """(path, definition, confidence) for a call, "external", or None when it cannot be told."""
        if expr[0] == "i" and expr[1] and self.rule(path).typed_by_brackets:
            value = self.value(path, scope, expr[1])
            expr = expr[1] if value and value[0] == "D" else expr
        if expr[0] == "a":
            owner, value = self.reach(path, scope, expr, call=True)
            if expr[1] and (not value or value[0] == "K" and owner[0] == "G"):
                owner, value = next(self.namesakes(path, scope, expr[1], expr[2]), (owner, value))
            if not owner:
                return None
            sure = owner[0] in "MPDsU"
        elif expr[0] == "t":                         # node := node{}: only a type can stand here
            value, owner, sure = self.type_name(path, scope, expr[1]), None, True
        else:
            value = self.called(path, scope, expr)
            owner, sure = None, expr[0] in "ng"
        if not value:
            return "external" if owner and owner[0] == "K" else None
        if value[0] == "G" and value[1]:
            value = value[1]
        tag = value[0]
        if tag == "X" or tag == "K":
            return "external"
        if tag == "D":
            return value[1], value[2], "exact" if sure else "inferred"
        if tag == "I" and owner and owner[0] == "D" and self.facts[value[1]].defs[value[2]].form == "enum":
            return value[1], value[2], "exact"
        if tag in "Is" and not (owner and owner[0] == "C"):      # calling an object
            for hook in self.rules[self.facts[path].lang].call_hooks:
                found = self.class_member(value[1], value[2], hook)
                if found and found[0] == "D":
                    return found[1], found[2], "inferred"
            return None
        return None


def filled(expr, names):
    """A type, with the parameters of a template replaced by what they stand for."""
    if not names or not expr:
        return expr
    if expr[0] == "n":
        return names.get(expr[1], expr)
    if expr[0] == "g":
        return ("g", expr[1], tuple(filled(t, names) for t in expr[2]))
    return ("a", filled(expr[1], names), expr[2]) if expr[0] == "a" else expr
