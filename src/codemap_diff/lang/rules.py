"""How each language finds what an import means."""
from __future__ import annotations

import posixpath
import sys
from collections import defaultdict

UNKNOWN = ("?",)


class Rules:
    lang = ""
    class_scope_visible = False      # a method body sees its class's names without a receiver
    implicit_this = False
    body_sees_members = False        # the body of a class, but not of its methods, sees what the class defines
    methods_apart = False            # methods have names of their own: a field or variable called the same does not hide them
    constructors = False             # a method named like its class is the constructor
    spaces = False                   # what a name means depends on the namespace around it
    handed_on: frozenset = frozenset()   # methods of wrappers that give what is inside: shared.lock()
    call_hooks: tuple[str, ...] = ()
    each_hooks: tuple[str, ...] = ()     # methods that say what an object gives one by one
    typed_by_brackets = False            # Box[int](x) makes a Box
    pointers = False                     # p[3] is what p points to

    def __init__(self, linker):
        self.linker = linker

    def prepare(self):
        """Build indexes once every file is known."""

    def replaces(self, cls, d, other) -> bool:
        """Which of two methods with one name counts in a class: the one written last, unless the language says otherwise."""
        return True

    def importing(self, path, imp, seen=None):
        """The value an import binds, or None when it cannot be found."""
        return None

    def outer_name(self, path, scope, name):
        """A name that nothing around a place explains."""
        return self.linker.module_name(path, name)

    def beyond(self, path, name, seen=None):
        """Top-level names visible without an import: same package, included headers."""
        return None

    def type_beside(self, path, scope, value):
        """The type that has the name of this function, in a language where both may exist."""
        return None

    def package_member(self, value, name):
        return None

    def namesake(self, value):
        """A module called like this function, where both may exist."""
        return None

    def target_files(self, path, imp):
        """Files an import depends on, for the import edge."""
        value = self.importing(path, imp)
        return files_of(value)

    def needed(self, path, target) -> bool:
        """Whether a type needs the file its base stands in. `typedef struct x x_t` does well without it."""
        return True

    def external(self, path, imp):
        """The outside package an import needs, or None (standard library, or inside the repository)."""
        return None

    def missing(self, path, imp):
        """True when the import points into this repository but nothing is there."""
        return False

    def spell(self, imp) -> str:
        """An import the way it stands in the code."""
        return imp.module + (f".{imp.name}" if imp.name else "")

    # What other code may rely on: names that are public, at the place where others look for them.
    def public(self, path, d) -> bool:
        return not d.name.startswith("_")

    def address(self, path):
        """What a file is to those who import from it. Moving it matters only when this changes."""
        return path

    def at(self, address, name):
        """What is found under a name at an address."""
        return self.linker.module_name(address, name) if address in self.linker.facts else None


def files_of(value):
    return [value[1]] if value and value[0] in "MDI" else []


def closeness(a: str, b: str) -> int:
    """How many leading directories two paths share."""
    n = 0
    for x, y in zip(a.split("/"), b.split("/")):
        if x != y:
            break
        n += 1
    return n


def nearest(folders, path) -> list[str]:
    """Orders the folders of packages that carry the same name, as copies among test data do.

    First the one around the file that asks, then the closest, then the least hidden.
    """
    def rank(folder):
        depth = folder.count("/") + bool(folder)
        around = not folder or path.startswith(folder + "/")
        return (not around, -depth if around else -closeness(folder, path), depth, folder)
    return sorted(folders, key=rank)


class PythonRules(Rules):
    lang = "python"
    body_sees_members = True
    call_hooks = ("__call__", "forward")       # calling a torch module runs forward()
    each_hooks = ("__iter__", "__getitem__")
    typed_by_brackets = True
    STDLIB = frozenset(sys.stdlib_module_names)

    def prepare(self):
        self.found = {}
        files = self.linker.files
        py = [p for p in files if p.endswith((".py", ".pyi"))]
        self.py = set(py)
        packages = {posixpath.dirname(p) for p in py if posixpath.basename(p) in ("__init__.py", "__init__.pyi")}
        self.packages = packages
        roots = {""}
        for d in packages:
            top = d
            while posixpath.dirname(top) in packages and top:
                top = posixpath.dirname(top)
            roots.add(posixpath.dirname(top))
        # A root outside the importing file's own path only counts when it is installable.
        self.installable = {
            r for r in roots
            if r == "" or any(posixpath.join(d, n) in files for d in (r, posixpath.dirname(r)) for n in ("pyproject.toml", "setup.py", "setup.cfg"))
            or posixpath.basename(r) in ("src", "lib", "python")
        }
        self.index = defaultdict(list)          # dotted name -> [(root, value)]
        self.dirs = set()
        for p in sorted(py):
            d = posixpath.dirname(p)
            while d not in self.dirs:
                self.dirs.add(d)
                if not d:
                    break
                d = posixpath.dirname(d)
        for p in sorted(py, key=lambda p: (p.endswith(".pyi"), p)):
            stem = p.rsplit(".", 1)[0]
            if stem.endswith("__init__"):
                stem = stem[:-9].rstrip("/")
            for r in self.roots_of(p, roots):
                rel = stem[len(r):].strip("/") if r else stem
                if rel:
                    self.index[rel.replace("/", ".")].append((r, ("M", p)))
        for d in sorted(self.dirs - packages - {""}):
            for r in self.roots_of(d + "/", roots):
                rel = d[len(r):].strip("/") if r else d
                if rel:
                    self.index[rel.replace("/", ".")].append((r, ("P", d, "python")))

    @staticmethod
    def roots_of(path, roots):
        out, d = [], posixpath.dirname(path.rstrip("/"))
        while True:
            if d in roots:
                out.append(d)
            if not d:
                return out
            d = posixpath.dirname(d)

    def beside(self, base, parts):
        """A module below a directory."""
        target = "/".join([p for p in (base, *parts) if p])
        for p in (f"{target}.py", f"{target}/__init__.py", f"{target}.pyi", f"{target}/__init__.pyi") if parts else (f"{base}/__init__.py", f"{base}/__init__.pyi"):
            if p in self.py:
                return ("M", p)
        return ("P", target, "python") if target in self.dirs else None

    def find(self, path, module, level=0):
        here = posixpath.dirname(path)
        key = (here, module, level)
        if key not in self.found:
            self.found[key] = self._find(path, here, module, level)
        return self.found[key]

    def _find(self, path, here, module, level):
        if level:
            base = here
            for _ in range(level - 1):
                base = posixpath.dirname(base)
            return self.beside(base, [p for p in module.split(".") if p])
        found = [(r, v) for r, v in self.index.get(module, ()) if r in self.installable or path.startswith(r + "/")]
        if found:
            return max(found, key=lambda rv: (rv[1][0] == "M", closeness(rv[1][1], path)))[1]
        if here not in self.packages and module.split(".")[0] not in self.STDLIB:
            near = self.beside(here, module.split("."))
            if near and near[1] != here:
                return near
        return None

    def inside(self, path, module):
        """Whether an absolute module name belongs to this repository."""
        head = module.split(".")[0]
        return any(r in self.installable or path.startswith(r + "/") for r, v in self.index.get(head, ()) if v[0] == "M")

    def importing(self, path, imp, seen=None):
        module = self.find(path, imp.module, imp.level)
        if imp.star:
            return module
        if imp.name is None:
            if imp.alias == imp.module or imp.alias != imp.module.split(".")[0] or "." not in imp.module:
                return module or self.outside(path, imp)
            return self.find(path, imp.alias) or self.outside(path, imp)       # import a.b binds a
        if module is None:
            return self.outside(path, imp)
        if module[0] == "P":
            return self.package_member(module, imp.name)
        if module[1] not in self.linker.facts:
            return None
        value = self.linker.module_name(module[1], imp.name, seen)
        return value if value else self.submodule(module[1], imp.name)

    def outside(self, path, imp):
        if imp.level or self.inside(path, imp.module):
            return None
        if imp.name is None:
            return ("X", imp.module if imp.alias != imp.module.split(".")[0] else imp.alias)
        return ("X", f"{imp.module}.{imp.name}")

    def submodule(self, path, name):
        if posixpath.basename(path).startswith("__init__."):
            return self.beside(posixpath.dirname(path), [name])
        return None

    def package_member(self, value, name):
        return self.beside(value[1], [name])

    def beyond(self, path, name, seen=None):
        found = self.submodule(path, name)
        if found:
            return found
        return UNKNOWN if "__getattr__" in self.linker.top[path] else None

    def target_files(self, path, imp):
        module = self.find(path, imp.module, imp.level)
        if module is None:
            return []
        if imp.name is None:
            return files_of(module)
        value = self.importing(path, imp)
        found = files_of(value)
        if found and value[0] == "I":
            found = []                                # a module-level object: depend on the module that holds it
        return found or files_of(module)

    def external(self, path, imp):
        if imp.level or self.inside(path, imp.module) or self.find(path, imp.module):
            return None
        head = imp.module.split(".")[0]
        return None if head in self.STDLIB or head == "__future__" else head

    def spell(self, imp):
        return "." * imp.level + imp.module + (f"{'.' if imp.module else ''}{imp.name}" if imp.name else "")

    def missing(self, path, imp):
        if imp.star:
            return False
        module = self.find(path, imp.module, imp.level)
        if module is None:
            return bool(imp.level) or self.inside(path, imp.module)
        return imp.name is not None and self.importing(path, imp) is None
