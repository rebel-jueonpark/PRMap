"""What names mean in C and C++: those of a file, and those of every header it includes."""
from __future__ import annotations

import posixpath
from collections import defaultdict

from .rules import Rules, closeness

C_HEADERS = frozenset(
    "assert complex ctype errno fenv float inttypes iso646 limits locale math setjmp signal stdalign stdarg stdatomic stdbool stddef stdint "
    "stdio stdlib stdnoreturn string tgmath threads time uchar wchar wctype unistd fcntl pthread dlfcn dirent sched poll memory malloc strings".split()
)
UNKNOWN = ("?",)


class CppRules(Rules):
    lang = "cpp"
    class_scope_visible = True
    implicit_this = True
    constructors = True
    spaces = True
    pointers = True
    handed_on = frozenset("get lock value value_or load release begin end front back".split())
    call_hooks = ("operator()",)

    def prepare(self):
        linker = self.linker
        self.facts = {p: f for p, f in linker.facts.items() if f.lang == "cpp"}
        self.by_name = defaultdict(list)                     # file name -> paths
        for p in linker.files:
            self.by_name[posixpath.basename(p)].append(p)
        self.folders = {d for p in linker.files for d in p.split("/")[:-1]}
        self.found: dict[tuple[str, str, bool], str | None] = {}
        self._seen: dict[str, frozenset] = {}
        self._near: dict[tuple[str, str], dict[str, int]] = {}
        self._names: dict = {}
        self._busy: set = set()
        self._code: dict = {}
        self.index = defaultdict(list)                       # name -> definitions outside of classes
        self.variables = defaultdict(list)
        self.code = defaultdict(list)                        # (namespace, name) -> functions with their code
        self.known = set()                                   # every namespace
        self.promises = defaultdict(set)                     # class name -> files that only say `class Name;`
        self.moved: dict[tuple[str, int], str] = {}          # definitions whose namespace is not written around them
        self.open_macros()
        for path, f in self.facts.items():
            for i, d in enumerate(f.defs):
                if d.parent < 0 and d.form != "part":
                    self.index[d.name].append((path, i))
                    if d.kind == "function" and d.form == "" and "static" not in d.marks:
                        self.code[(self.space(path, i), d.name)].append((path, i))
            for scope, name in f.binds:
                if scope < 0:
                    self.variables[name].append(path)
            for kind, name, _ in f.uses:
                if kind == "promise":
                    self.promises[name].add(path)
        self.join_parts()

    def space(self, path, i) -> str:
        """The namespace of a definition."""
        return self.moved.get((path, i)) or self.facts[path].defs[i].space

    def open_macros(self):
        """Namespaces, also those that a macro such as FOO_BEGIN_NAMESPACE opens."""
        opens, self.means = {}, {}
        for f in self.facts.values():
            for kind, text, _ in f.uses:
                if kind in ("opens", "means"):
                    (opens if kind == "opens" else self.means).setdefault(*text.split(" ", 1))
        opens = {macro: self.means.get(space, space) for macro, space in opens.items()}
        for path, f in self.facts.items():
            opened = [(line, opens[text]) for kind, text, line in f.uses if kind == "opened by" and text in opens]
            spaces = {(space, line) for kind, space, line in f.uses if kind == "namespace"}
            if opened:
                start, outer = min(opened)
                spaces = {(f"{outer}::{space}" if line > start else space, line) for space, line in spaces} | {(outer, start)}
                for i, d in enumerate(f.defs):
                    if d.line > start and d.form != "macro":
                        self.moved[(path, i)] = f"{outer}::{d.space}" if d.space else outer
            for space, _ in spaces:
                parts = space.split("::")
                self.known.update("::".join(parts[:n]) for n in range(1, len(parts) + 1))

    def join_parts(self):
        """Methods written outside of their class, usually in another file."""
        linker, groups, spaces = self.linker, defaultdict(list), []
        for path, f in self.facts.items():
            for i, d in enumerate(f.defs):
                if d.form != "part":
                    continue
                names = names_of(d.returns)
                value = self.outer_name(path, i, names[0])
                for name in names[1:]:
                    value = linker.member(value, name) if value else None
                if value and value[0] == "D" and linker.facts[value[1]].defs[value[2]].kind == "class":
                    groups[value[1:]].append((True, path, i))
                elif value and value[0] == "P":
                    spaces.append((path, i, value[1]))
        linker.join([[(False, *whole), *parts] for whole, parts in groups.items()])
        for path, i, space in spaces:
            for j, d in enumerate(self.facts[path].defs):
                if d.parent == i:
                    self.moved[(path, j)] = space
                    self.index[d.name].append((path, j))
                    self.code[(space, d.name)].append((path, j))
        linker._mro.clear()
        self._names.clear()
        self._code.clear()

    # -- includes ------------------------------------------------------------------------------
    def file(self, path, imp):
        """The file an #include means."""
        key = (posixpath.dirname(path), imp.module, bool(imp.level))
        if key not in self.found:
            self.found[key] = self._file(*key)
        return self.found[key]

    def _file(self, here, name, quoted):
        name = posixpath.normpath(name)
        if quoted:
            beside = posixpath.normpath(posixpath.join(here, name))
            if beside in self.linker.files:
                return beside
        base = posixpath.basename(name)
        if not quoted and "/" not in name and (base.rsplit(".", 1)[0] in C_HEADERS or "." not in base):
            return None
        while name.startswith("../"):
            name = name[3:]
        options = [p for p in self.by_name.get(base, ()) if p == name or p.endswith("/" + name)]
        if not quoted and "/" not in name:
            options = [p for p in options if posixpath.basename(posixpath.dirname(p)) in ("", "include", "inc", "src")]
        return max(options, key=lambda p: (closeness(p, here + "/"), -p.count("/"), p)) if options else None

    def seen(self, path) -> frozenset:
        """Every file whose text ends up in this one."""
        known = self._seen.get(path)
        if known is None:
            found, todo = set(), [path]
            while todo:
                p = todo.pop()
                f = self.facts.get(p)
                for imp in f.imports if f else ():
                    target = self.file(p, imp)
                    if target and target not in found:
                        found.add(target)
                        todo.append(target)
            known = self._seen[path] = frozenset(found | {path})
        return known

    # -- names ---------------------------------------------------------------------------------
    def near(self, path, space) -> dict[str, int]:
        """Namespaces whose names need no qualifier here, the closest first."""
        key = (path, space)
        found = self._near.get(key)
        if found is None:
            f = self.facts[path]
            around = [space]
            while space:
                space = space.rpartition("::")[0]
                around.append(space)
            if key[1] == "":                                 # outside of every definition: any namespace of the file
                for i in range(len(f.defs)):
                    part = self.space(path, i)
                    while part and part not in around:
                        around.insert(0, part)
                        part = part.rpartition("::")[0]
            for kind, name, _ in f.uses:
                if kind == "using":
                    around += [full for full in (f"{s}::{name}" if s else name for s in list(around)) if full in self.known]
            found = self._near[key] = {s: n for n, s in reversed(list(enumerate(around)))}
        return found

    def outer_name(self, path, scope, name):
        space = self.space(path, scope) if scope >= 0 else ""
        key = (path, space, name)
        if key not in self._names:
            self._names[key] = None                          # stops names that lead to themselves
            self._names[key] = self._outer_name(path, space, name)
        return self._names[key]

    def _outer_name(self, path, space, name):
        near, name = self.near(path, space), self.means.get(name, name)
        options = self.index.get(name)
        if options:
            found = self.pick(path, options, near) or self.promised(path, options, near, name)
            if found:
                return found
        for s in near:
            full = f"{s}::{name}" if s else name
            if full in self.known:
                return ("P", full, "cpp", path)
        return self.variable(path, name) or (("X", "std") if name == "std" else None)

    def variable(self, path, name):
        """A global variable, or a name taken over with `using`."""
        for p in self.variables.get(name, ()):
            if (p, name) not in self._busy and (p == path or p in self.seen(path)):
                self._busy.add((p, name))                    # using a::x; leads back here when a has no x
                try:
                    return self.linker.first(p, -1, self.facts[p].binds[(-1, name)]) or UNKNOWN
                finally:
                    self._busy.discard((p, name))
        return None

    def pick(self, path, options, near):
        best, rank = None, None
        for p, i in options:
            d = self.facts[p].defs[i]
            space = self.space(p, i)
            if space not in near or p != path and ("static" in d.marks and not is_header(p) or p not in self.seen(path)):
                continue
            key = (-near[space], d.form != "declaration", p == path, closeness(p, path), p)
            if rank is None or key > rank:
                best, rank = (p, i), key
        return ("D", *self.implementation(*best)) if best else None

    def promised(self, path, options, near, name):
        """A class that is only announced here (class Env;), when it is clear which one that is."""
        if self.promises.get(name, frozenset()).isdisjoint(self.seen(path)):
            return None
        found = [(p, i) for p, i in options if self.facts[p].defs[i].kind == "class" and self.space(p, i) in near]
        if len(found) > 1:
            found = [(p, i) for p, i in found if is_header(p)]
        return ("D", *found[0]) if len(found) == 1 else None

    def implementation(self, path, i):
        """From a declared function to its code."""
        d = self.facts[path].defs[i]
        if d.form != "declaration" or d.kind != "function":
            return path, i
        key = (path, i)
        if key not in self._code:
            stem = posixpath.basename(path).rsplit(".", 1)[0]
            every = self.code.get((self.space(path, i), d.name), ())
            options = [(p, j) for p, j in every if p == path or path in self.seen(p)] or (every if len(every) == 1 else ())
            self._code[key] = max(options, key=lambda o: (posixpath.basename(o[0]).rsplit(".", 1)[0] == stem, closeness(o[0], path), o[0])) if options else key
        return self._code[key]

    def package_member(self, value, name):
        _, space, _, path = value
        full = f"{space}::{name}"
        if full in self.known:
            return ("P", full, "cpp", path)
        options = self.index.get(name)
        found = self.pick(path, options, {space: 0}) or self.promised(path, options, {space: 0}, name) if options else None
        return found or self.variable(path, name) or (("X", full) if space.split("::")[0] == "std" else None)

    # -- edges ---------------------------------------------------------------------------------
    def target_files(self, path, imp):
        target = self.file(path, imp)
        return [target] if target else []

    def external(self, path, imp):
        head = imp.module.split("/")[0]
        if "/" not in imp.module or head in ("sys", "bits", "asm", "linux", "arpa", "net", "netinet", "experimental", "..", ".") or head in self.folders:
            return None
        return head

    def spell(self, imp):
        return imp.module

    def public(self, path, d):
        return is_header(path) and "static" not in d.marks

    def at(self, address, name):
        options = self.index.get(name)
        spaces = {self.space(p, i): 0 for p, i in options or ()}
        return self.pick(address, options, spaces) if options and address in self.facts else None

    def missing(self, path, imp):
        return bool(imp.level) and self.file(path, imp) is None and self.external(path, imp) is None


def is_header(path) -> bool:
    return path.rsplit(".", 1)[-1].startswith(("h", "i", "tpp", "cuh"))


def names_of(expr) -> list[str]:
    return [expr[1]] if expr[0] == "n" else [*names_of(expr[1]), expr[2]]
