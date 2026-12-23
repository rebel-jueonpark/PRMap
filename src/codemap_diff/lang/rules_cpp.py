"""What names mean in C and C++: those of a file, and those of every header it includes."""
from __future__ import annotations

import posixpath
from collections import defaultdict

from ..facts import is_test
from .rules import Rules, closeness

C_HEADERS = frozenset(
    "assert complex ctype errno fenv float inttypes iso646 limits locale math setjmp signal stdalign stdarg stdatomic stdbool stddef stdint "
    "stdio stdlib stdnoreturn string tgmath threads time uchar wchar wctype unistd fcntl pthread dlfcn dirent sched poll memory malloc strings "
    "aio alloca byteswap elf endian err error execinfo features fnmatch ftw getopt glob grp iconv ifaddrs langinfo libgen link mqueue netdb omp paths "
    "pty pwd regex search semaphore spawn syslog termios ucontext utime utmpx wordexp windows winsock2 io direct process conio tchar".split()
)
VENDORED = frozenset("deps third_party third-party thirdparty 3rdparty 3rd_party vendor vendors external externals extern submodules".split())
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
        self.searched = self.search_folders()
        self._seen: dict[str, frozenset] = {}
        self._near: dict[tuple[str, str], dict[str, int]] = {}
        self._names: dict = {}
        self._busy: set = set()
        self._code: dict = {}
        self.index = defaultdict(list)                       # name -> definitions outside of classes
        self.variables = defaultdict(list)
        self.private: set[tuple[str, int]] = set()           # static functions and such, which only one program file sees
        self.known = set()                                   # every namespace
        self.promises = defaultdict(set)                     # class name -> files that only say `class Name;`
        self.wholes = defaultdict(set)                       # class name -> files that need its definition for `struct name x;`
        self.moved: dict[tuple[str, int], str] = {}          # definitions whose namespace is not written around them
        self.open_macros()
        for path, f in self.facts.items():
            self.private.update((path, int(text)) for kind, text, _ in f.uses if kind == "private")
            for i, d in enumerate(f.defs):
                if d.parent < 0 and d.form != "part":
                    self.index[d.name].append((path, i))
                    if "static" in d.marks:
                        self.private.add((path, i))
            for scope, name in f.binds:
                if scope < 0:
                    self.variables[name].append(path)
            for kind, name, _ in f.uses:
                if kind in ("promise", "whole"):
                    (self.promises if kind == "promise" else self.wholes)[name].add(path)
        self.join_parts()

    def replaces(self, cls, d, other):
        """Code written below the class says most, then what is only declared here: inline are mostly short forms of that."""
        def rank(d):
            return plainness(d), 1 if d.form == "declaration" else 0 if cls.line <= d.line <= cls.end else 2, d.returns is not None
        return rank(d) > rank(other)

    def space(self, path, i) -> str:
        """The namespace of a definition. C has none: what stands in a .c file is for `#ifdef __cplusplus`."""
        return "" if path.endswith(".c") else self.moved.get((path, i)) or self.facts[path].defs[i].space

    def open_macros(self):
        """Namespaces, also those that a macro such as FOO_BEGIN_NAMESPACE opens."""
        opens, self.means, names = {}, {}, []
        for f in self.facts.values():
            for kind, text, _ in f.uses:
                if kind in ("opens", "means"):
                    (opens if kind == "opens" else self.means).setdefault(*text.split(" ", 1))
                    names.append(text.split(" ", 1))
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
        self.written = {value: macro for macro, value in names if macro in self.known and value not in self.known}      # namespace FOO_NAMESPACE {

    def named(self, name) -> str:
        """The namespace that is meant by a name, which may be a macro, or what a macro stands for."""
        name = name if name in self.known else self.means.get(name, name)
        return self.written.get(name, name)

    def join_parts(self):
        """Methods written outside of their class, usually in another file."""
        linker, groups, spaces = self.linker, defaultdict(list), []
        for path, f in self.facts.items():
            for i, d in enumerate(f.defs):
                if d.form != "part":
                    continue
                names = names_of(d.returns)
                value = linker.as_type(path, i, self.outer_name(path, i, names[0]))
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
        linker._mro.clear()
        self._names.clear()
        self._code.clear()

    # -- includes ------------------------------------------------------------------------------
    def file(self, path, imp):
        """The file an #include means."""
        key = (path, imp.module, bool(imp.level))
        if key not in self.found:
            self.found[key] = self._file(*key)
        return self.found[key]

    def _file(self, path, name, quoted):
        beside, name, options = self.options(path, name, quoted)
        if beside or not options:
            return beside
        areas, ranked, bare = self.areas(path), [], "/" not in name
        for p in options:
            folder = p[:-len(name) - 1]
            names = [self.searched.get((area, folder), ()) for area in areas]
            proven = any(len(n) > (name in n) for n in names)
            above = not folder or path.startswith(folder + "/")
            if bare and not quoted and posixpath.dirname(path) == folder:
                if len(self.angled.get((areas[1], folder), ())) < 2:            # beside the file one writes "x.h", so <x.h> is another one
                    continue
            elif bare and not proven and not (above and folder.startswith(areas[-1])):
                if name == "config.h":                       # the one that ./configure writes, not that of some other program
                    continue
                if is_test(p) and not is_test(path) or not quoted and posixpath.basename(folder) not in ("include", "inc"):
                    continue
            # What the files of a folder include says more than how close a header is, and that says more than what others include.
            shared = closeness(p, path) if above or proven or p not in self.longer else -1
            level = max([area.count("/") + bool(area) + .5 for area, n in zip(areas, names) if n], default=0)
            ranked.append((max(shared, level), [len(n) for n in names], shared, -p.count("/"), p))
        return max(ranked)[-1] if ranked else None

    def options(self, path, name, quoted):
        """(the file right beside the one that asks, the name as it is looked for, every file that ends like it)"""
        name = posixpath.normpath(name)
        if quoted:
            beside = posixpath.normpath(posixpath.join(posixpath.dirname(path), name))
            if beside in self.linker.files:
                return beside, name, ()
        base = posixpath.basename(name)
        if not quoted and "/" not in name and (base.rsplit(".", 1)[0] in C_HEADERS or "." not in base):
            return None, name, ()
        while name.startswith("../"):
            name = name[3:]
        return None, name, [p for p in self.by_name.get(base, ()) if (p == name or p.endswith("/" + name)) and (quoted or p != path)]

    @staticmethod
    def areas(path):
        """The file, and the folders around it, out to the whole project or to the library it came with."""
        parts, out = path.split("/"), [path]
        stop = next((n + 2 for n, part in enumerate(parts[:-2]) if part in VENDORED), 0)
        for n in range(len(parts) - 1, stop - 1, -1):
            out.append("/".join(parts[:n]))
        return out

    def search_folders(self):
        """Where the compiler looks for headers. Build files say it in many ways, but an #include that only one file can answer says it too.

        (file or folder, folder searched for it) -> the names that prove it
        """
        proof, self.angled, self.longer = defaultdict(set), defaultdict(set), set()
        for path, f in self.facts.items():
            areas = self.areas(path)
            for imp in f.imports:
                beside, name, options = self.options(path, imp.module, bool(imp.level))
                if len(options) == 1 and name != "config.h":
                    if "/" in name:
                        self.longer.add(options[0])          # its usual name starts further up
                    for area in areas:
                        (proof if imp.level or "/" in name else self.angled)[(area, options[0][:-len(name) - 1])].add(name)
        for key, names in self.angled.items():
            if len(names) > 1 or key in proof:               # <one.h> alone may well be a header of the system
                proof[key] |= names
        return dict(proof)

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
                    name = self.named(name)
                    around += [full for full in (f"{s}::{name}" if s else name for s in list(around)) if full in self.known]
            found = self._near[key] = {s: n for n, s in enumerate(dict.fromkeys(around))}
        return found

    def outer_name(self, path, scope, name):
        space = self.space(path, scope) if scope >= 0 else ""
        key = (path, space, name)
        if key not in self._names:
            self._names[key] = None                          # stops names that lead to themselves
            self._names[key] = self._outer_name(path, space, name)
        return self._names[key]

    def _outer_name(self, path, space, name):
        near, name = self.near(path, space), self.named(name)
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
        best, rank, plain = None, None, path.endswith(".c")
        for p, i in options:
            d = self.facts[p].defs[i]
            space = self.space(p, i)
            if space not in near and not plain or p != path and p not in self.seen(path):
                continue
            key = (-near.get(space, 0), d.kind != "class", plainness(d) > -2, d.form != "declaration", p == path, closeness(p, path), p)
            if rank is None or key > rank:
                best, rank = (p, i), key
        return ("D", *self.implementation(*best)) if best else None

    def type_beside(self, path, scope, value):
        name, space = self.facts[value[1]].defs[value[2]].name, self.space(path, scope) if scope >= 0 else ""
        types = [(p, i) for p, i in self.index[name] if self.facts[p].defs[i].kind == "class"]
        near = self.near(path, space)
        return self.pick(path, types, near if self.space(*value[1:]) in near else {self.space(*value[1:]): 0}) if types else None

    def promised(self, path, options, near, name):
        """A class that is only announced here (class Env;), when it is clear which one that is."""
        seen = self.seen(path)
        if self.promises.get(name, frozenset()).isdisjoint(seen) or not self.wholes.get(name, frozenset()).isdisjoint(seen):
            return None                                      # `struct timeval x;` without a definition in sight: that is the one of the system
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
            stem, space, plain = posixpath.basename(path).rsplit(".", 1)[0], self.space(path, i), path.endswith(".c")
            found = [o for o in self.index[d.name] if self.coded(*o) and (plain or o[0].endswith(".c") or self.space(*o) == space)]
            shown, hidden = [o for o in found if o not in self.private], [o for o in found if o in self.private]
            around = [o for o in hidden if path in self.seen(o[0]) or o[0] in self.seen(path)]                 # in the same program file
            if key in self.private:
                options = around or [o for o in shown if path in self.seen(o[0]) or o[0] in self.seen(path)]
            else:
                options = [o for o in shown if path in self.seen(o[0])] or [o for o in shown if o[0] in self.seen(path)] \
                    or (shown if len({p for p, _ in shown}) == 1 else around)
            self._code[key] = max(options, key=lambda o: (posixpath.basename(o[0]).rsplit(".", 1)[0] == stem, closeness(o[0], path), o[0])) if options else key
        return self._code[key]

    def coded(self, path, i) -> bool:
        d = self.facts[path].defs[i]
        return d.kind in ("function", "method") and d.form == ""

    def package_member(self, value, name):
        _, space, _, path = value
        full = f"{space}::{name}"
        if full in self.known:
            return ("P", full, "cpp", path)
        options = self.index.get(name)
        found = self.pick(path, options, {space: 0}) or self.promised(path, options, {space: 0}, name) if options else None
        return found or self.variable(path, name) or (("X", full) if space.split("::")[0] == "std" else None)

    # -- edges ---------------------------------------------------------------------------------
    def needed(self, path, target):
        return target == path or target in self.seen(path)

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


def plainness(d) -> int:
    """Of functions with one name, a template counts less, and least what is written for one type of a template."""
    return 0 if not d.sig.startswith("template") else -2 if d.sig[8:].lstrip().startswith("<>") else -1


def names_of(expr) -> list[str]:
    return [expr[1]] if expr[0] == "n" else [*names_of(expr[1]), expr[2]]
