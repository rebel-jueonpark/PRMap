"""How Java finds types: by package, wherever the file lies."""
from __future__ import annotations

from collections import defaultdict

from .rules import Rules, closeness, files_of

OWN = ("java.", "javax.", "jdk.", "sun.", "com.sun.")


class JavaRules(Rules):
    lang = "java"
    class_scope_visible = True
    implicit_this = True
    methods_apart = True
    constructors = True

    def prepare(self):
        self.types = defaultdict(list)                       # (package, name) -> definitions
        self.packages, self.homes = {""}, set()              # every package, and those that hold types themselves
        for path, f in self.linker.facts.items():
            if f.lang != "java":
                continue
            for name, i in self.linker.top[path].items():
                if f.defs[i].kind == "class":
                    self.types[(f.package, name)].append((path, i))
            package = f.package
            self.homes.add(package)
            while package and package not in self.packages:
                self.packages.add(package)
                package = package.rpartition(".")[0]

    def type(self, path, package, name):
        found = self.types.get((package, name))
        if not found:
            return None
        best = found[0] if len(found) == 1 else max(found, key=lambda d: (closeness(d[0], path), d[0]))
        return ("D", *best)

    def named(self, path, full):
        """What a full name such as com.x.Outer.Inner stands for."""
        parts = full.split(".")
        for n in range(len(parts) - 1, -1, -1):
            package = ".".join(parts[:n])
            if package in self.packages:
                value = self.type(path, package, parts[n])
                for name in parts[n + 1:]:
                    value = (self.linker.member(value, name) or self.linker.member(value, name, call=True)) if value else None
                return value
        return None

    def importing(self, path, imp, seen=None):
        full = f"{imp.module}.{imp.name}" if imp.name else imp.module
        value = self.named(path, full)
        if value:
            return value
        if imp.star and imp.module in self.packages:
            return ("P", imp.module, "java", path)
        return None if self.owned(imp.module) else ("X", full)

    def owned(self, module):
        """Whether this repository has the package, or the class around an imported member."""
        while module:
            package, _, name = module.rpartition(".")
            if (package, name) in self.types or module in self.homes:
                return True
            module = package if name[:1].isupper() else ""
        return False

    def beyond(self, path, name, seen=None):
        value = self.type(path, self.linker.facts[path].package, name)
        return value or (("P", name, "java", path) if name in self.packages and name else None)

    def package_member(self, value, name):
        _, package, _, path = value
        inner = f"{package}.{name}"
        return self.type(path, package, name) or (("P", inner, "java", path) if inner in self.packages else None)

    def target_files(self, path, imp):
        if imp.star:
            value = self.importing(path, imp)
            return files_of(value)
        value = self.importing(path, imp)
        if value and value[0] == "D":
            return [value[1]]
        return files_of(self.named(path, imp.module))

    def external(self, path, imp):
        full = f"{imp.module}.{imp.name}" if imp.name else imp.module
        if full.startswith(OWN) or self.owned(imp.module) or self.named(path, full):
            return None
        parts = [p for p in imp.module.split(".") if not p[:1].isupper()]
        return ".".join(parts[:3]) or None

    def public(self, path, d):
        return "public" in d.sig.split("(")[0].split()

    def address(self, path):
        return self.linker.facts[path].package

    def at(self, address, name):
        return self.type("", address, name)

    def missing(self, path, imp):
        if imp.star or not self.owned(imp.module):
            return False
        return self.importing(path, imp) is None
