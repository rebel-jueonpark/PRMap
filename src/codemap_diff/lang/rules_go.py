"""How Go names packages: go.mod says where a module begins, a folder is a package."""
from __future__ import annotations

import posixpath
import re
from collections import Counter, defaultdict

from .rules import Rules, files_of, nearest

MODULE = re.compile(rb"^module\s+\"?([^\s\"]+)", re.M)
BUILTINS = frozenset("append cap clear close complex copy delete imag len max min panic print println real recover".split())


class GoRules(Rules):
    lang = "go"
    typed_by_brackets = True

    def prepare(self):
        linker = self.linker
        modules = defaultdict(list)
        for p, data in linker.configs.items():
            if posixpath.basename(p) == "go.mod" and (m := MODULE.search(data)):
                modules[m[1].decode()].append(posixpath.dirname(p))
        self.modules = sorted(modules.items(), key=lambda item: (-len(item[0]), item[0]))
        self.names: dict[tuple[str, str], dict[str, str]] = defaultdict(dict)      # (folder, package) -> name -> file
        clauses = defaultdict(Counter)
        parts = defaultdict(list)
        for path, f in linker.facts.items():
            if f.lang != "go":
                continue
            here = posixpath.dirname(path)
            clauses[here][f.package] += not path.endswith("_test.go")
            names = self.names[(here, f.package)]
            for name, i in linker.top[path].items():
                if f.defs[i].form != "part":
                    names.setdefault(name, path)
            for (scope, name) in f.binds:
                if scope < 0:
                    names.setdefault(name, path)
            for i, d in enumerate(f.defs):
                if d.kind == "class" and d.parent < 0:
                    parts[(here, f.package, d.name)].append((d.form == "part", path, i))
        self.package = {here: min(c, key=lambda name: (-c[name], name)) for here, c in clauses.items()}
        linker.join(parts.values())
        for path, f in linker.facts.items():                 # a package may be called differently than its folder
            if f.lang == "go":
                for imp in f.imports:
                    folder = self.folder(path, imp.module)
                    real = self.package.get(folder) if folder is not None else None
                    if real and imp.alias and imp.alias != real and imp.alias == imp.module.rsplit("/", 1)[-1]:
                        linker.imported[path][(-1, real)].append(imp)

    def folder(self, path, module):
        """The folder of a package in this repository."""
        for name, folders in self.modules:
            if module == name or module.startswith(name + "/"):
                return posixpath.join(nearest(folders, path)[0], module[len(name) + 1:]).rstrip("/")
        return None

    def outer_name(self, path, scope, name):
        return self.linker.module_name(path, name) or (("X", name) if name in BUILTINS else None)

    def importing(self, path, imp, seen=None):
        folder = self.folder(path, imp.module)
        if folder is None:
            return ("X", imp.module)
        return ("P", folder, "go") if folder in self.package else None

    def package_member(self, value, name):
        path = self.names.get((value[1], self.package.get(value[1])), {}).get(name)
        return self.linker.module_name(path, name) if path else None

    def beyond(self, path, name, seen=None):
        other = self.names.get((posixpath.dirname(path), self.linker.facts[path].package), {}).get(name)
        return self.linker.module_name(other, name, seen) if other and other != path else None

    def target_files(self, path, imp):
        value = self.importing(path, imp)
        if not value or value[0] != "P":
            return []
        found = {}
        for alias, member, _line in self.linker.facts[path].uses:
            if alias == imp.alias or alias == self.package.get(value[1]):
                home = self.names.get((value[1], self.package[value[1]]), {}).get(member)
                if home:
                    found[home] = None
        if not found:                                         # imported for its side effects, or with a dot
            files = sorted(p for (d, name), names in self.names.items() if d == value[1] and name == self.package[d] for p in names.values())
            found = dict.fromkeys(files[:1])
        return list(found)

    def external(self, path, imp):
        head = imp.module.split("/")
        if "." not in head[0] or self.folder(path, imp.module) is not None:
            return None
        return "/".join(head[:3] if head[0] in ("github.com", "gitlab.com", "bitbucket.org", "golang.org") else head[:2])

    def spell(self, imp):
        return imp.module

    def public(self, path, d):
        return d.name[:1].isupper() and not path.endswith("_test.go")

    def address(self, path):
        return posixpath.dirname(path), self.linker.facts[path].package

    def at(self, address, name):
        path = self.names.get(address, {}).get(name)
        return self.linker.module_name(path, name) if path else None

    def missing(self, path, imp):
        folder = self.folder(path, imp.module)
        return folder is not None and folder not in self.package
