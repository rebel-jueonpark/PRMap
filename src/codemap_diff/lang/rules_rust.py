"""How Rust finds modules: Cargo.toml names the crates, `mod x;` says which file belongs where."""
from __future__ import annotations

import posixpath
from collections import defaultdict

from .rules import UNKNOWN, Rules, closeness, files_of, nearest

try:
    import tomllib
except ModuleNotFoundError:                                  # Python 3.10
    import tomli as tomllib

STD = frozenset({"std", "core", "alloc", "proc_macro", "test"})


class Crate:
    def __init__(self, folder, manifest):
        package = manifest.get("package") or {}
        lib = manifest.get("lib") or {}
        self.folder, self.manifest = folder, manifest
        self.package = package.get("name", posixpath.basename(folder))
        self.name = lib.get("name", self.package).replace("-", "_")
        self.lib = posixpath.normpath(posixpath.join(folder, lib.get("path", "src/lib.rs")))
        self.needs: dict[str, tuple[str, str | None]] = {}    # name in the code -> (package, folder when it is local)


class RustRules(Rules):
    lang = "rust"
    class_scope_visible = True
    methods_apart = True
    handed_on = frozenset(
        "unwrap expect lock read write borrow borrow_mut as_ref as_mut clone unwrap_or_default unwrap_or unwrap_or_else get get_mut into_inner to_owned "
        "as_deref as_deref_mut cloned copied ok ok_or ok_or_else map_err context with_context deref deref_mut upgrade downgrade take try_lock try_read "
        "try_write get_or_init get_or_insert_with load into".split()
    )

    def prepare(self):
        linker = self.linker
        self.facts = {p: f for p, f in linker.facts.items() if f.lang == "rust"}
        self.crates: dict[str, Crate] = {}
        shared: dict[str, dict] = {}                         # what a workspace says for all of its members
        for path, data in linker.configs.items():
            if posixpath.basename(path) != "Cargo.toml":
                continue
            try:
                manifest = tomllib.loads(data.decode("utf-8", "replace"))
            except (tomllib.TOMLDecodeError, RecursionError):
                continue
            folder = posixpath.dirname(path)
            if "package" in manifest:
                self.crates[folder] = Crate(folder, manifest)
            shared[folder] = (manifest.get("workspace") or {}).get("dependencies") or {}
        self.by_name = defaultdict(list)                     # package -> folders
        for folder in sorted(self.crates):
            self.by_name[self.crates[folder].package].append(folder)
        for crate in self.crates.values():
            self.needs_of(crate, shared)
        self.home: dict[str, tuple[str, str | None, Crate | None]] = {}      # file -> (first file of its crate, parent module, crate)
        self.children: dict[tuple[str, int, str], str] = {}
        self.places: dict[str, tuple[str, str]] = {}         # file -> (the file that says `mod x;`, x)
        self._addresses = None
        for folder in sorted(self.crates):
            for root in self.roots(self.crates[folder]):
                self.walk(root, self.crates[folder])
        for path in self.facts:                              # files that no `mod` leads to
            if path not in self.home:
                crate = self.crate_of(path)
                root = crate.lib if crate and crate.lib in self.facts else path
                self.home[path] = (root, self.above(path), crate)
        for path, (root, parent, _) in self.home.items():
            memo, up, name = linker._memo, parent, "super::"
            memo[(path, "crate")], memo[(path, "self::")] = ("M", root), ("M", path)
            while up and name not in memo and len(name) < 60:
                memo[(path, name)] = ("M", up)
                up, name = self.home[up][1] if up in self.home else None, name + "super::"
        self.macros = defaultdict(list)                      # (package folder, name) -> macros
        self.exported = defaultdict(list)                    # the ones that other crates may use
        for path, f in self.facts.items():
            folder = self.folder(path)
            for i, d in enumerate(f.defs):
                if d.form == "macro":
                    self.macros[(folder, d.name)].append((path, i))
                    if any("macro_export" in m for m in d.marks):
                        self.exported[(folder, d.name)].append((path, i))
                elif d.kind == "function" and any(m.startswith("#[proc_macro]") for m in d.marks):
                    self.exported[(folder, d.name + "!")].append((path, i))
        self.join_parts()

    def join_parts(self):
        """impl blocks away from their type."""
        linker, groups = self.linker, defaultdict(list)
        for path, f in self.facts.items():
            for i, d in enumerate(f.defs):
                if d.form == "part" and d.returns:
                    value = linker.type_name(path, d.parent, d.returns)
                    if value and value[0] == "D" and value[1:] != (path, i) and linker.facts[value[1]].defs[value[2]].kind == "class":
                        groups[value[1:]].append((True, path, i))
        linker.join([[(False, *whole), *parts] for whole, parts in groups.items()])
        linker._mro.clear()

    def needs_of(self, crate, shared):
        tables = [crate.manifest, *(t for t in (crate.manifest.get("target") or {}).values() if isinstance(t, dict))]
        for table in tables:
            for kind in ("dependencies", "dev-dependencies", "build-dependencies"):
                for name, spec in (table.get(kind) or {}).items():
                    folder = crate.folder
                    if isinstance(spec, dict) and spec.get("workspace"):
                        around = [d for d in shared if name in shared[d] and (not d or crate.folder == d or crate.folder.startswith(d + "/"))]
                        folder = max(around, key=len, default="")
                        spec = shared[folder].get(name) if around else spec
                    spec = spec if isinstance(spec, dict) else {}
                    package = spec.get("package", name)
                    local = posixpath.normpath(posixpath.join(folder, spec["path"])) if spec.get("path") else None
                    if local not in self.crates:
                        local = nearest(self.by_name[package], crate.folder + "/")[0] if package in self.by_name and (local or not spec.get("git")) else None
                    crate.needs[name.replace("-", "_")] = (package, local)

    def roots(self, crate):
        """The first file of each program and library in a package."""
        manifest, at = crate.manifest, lambda *p: posixpath.normpath(posixpath.join(crate.folder, *p))
        found = [crate.lib, at("src/main.rs")]
        for kind in ("bin", "example", "test", "bench"):
            found += [at(t["path"]) for t in manifest.get(kind) or () if isinstance(t, dict) and isinstance(t.get("path"), str)]
        for folder in ("src/bin", "examples", "tests", "benches"):
            base = at(folder) + "/"
            for p in self.facts:
                rest = p[len(base):] if p.startswith(base) else ""
                if rest and ("/" not in rest or rest.count("/") == 1 and rest.endswith("/main.rs")):
                    found.append(p)
        found.append(at("build.rs"))
        return [p for p in dict.fromkeys(found) if p in self.facts]

    def walk(self, root, crate):
        stack = [(root, None, posixpath.dirname(root))]
        while stack:
            path, parent, folder = stack.pop()
            if path in self.home:
                continue
            self.home[path] = (root, parent, crate)
            defs = self.facts[path].defs
            for imp in self.facts[path].imports:
                if imp.module != "mod" and not imp.module.startswith("mod "):
                    continue
                inside, scope = [], imp.scope
                while scope >= 0:
                    inside.insert(0, defs[scope].name)
                    scope = defs[scope].parent
                given = imp.module[4:]
                if given:
                    options = [posixpath.join(posixpath.dirname(path), *inside, given)]
                else:
                    base = posixpath.join(folder, *inside, imp.name)
                    options = [f"{base}.rs", f"{base}/mod.rs"]
                child = next((p for p in map(posixpath.normpath, options) if p in self.facts), None)
                if child:
                    self.children.setdefault((path, imp.scope, imp.name), child)
                    if child not in self.home:
                        self.places.setdefault(child, (path, "::".join([*inside, imp.name])))
                    own = posixpath.basename(child) == "mod.rs" or given
                    stack.append((child, path, posixpath.dirname(child) if own else child[:-3]))

    def crate_of(self, path):
        folder = posixpath.dirname(path)
        while True:
            if folder in self.crates:
                return self.crates[folder]
            if not folder:
                return None
            folder = posixpath.dirname(folder)

    def above(self, path):
        folder = posixpath.dirname(path)
        if posixpath.basename(path) == "mod.rs":
            folder = posixpath.dirname(folder)
        return next((p for p in (f"{folder}/mod.rs", f"{folder}.rs", f"{folder}/lib.rs", f"{folder}/main.rs") if p in self.facts and p != path), None)

    # -- paths ---------------------------------------------------------------------------------
    def crate_named(self, path, name):
        """Another crate, seen from a file."""
        if name in STD:
            return ("X", name)
        root, _, crate = self.home.get(path, (None, None, None))
        if crate is None:
            return None
        if name == crate.name and root != crate.lib and crate.lib in self.facts:
            return ("M", crate.lib)
        need = crate.needs.get(name)
        if not need:
            return None
        local = self.crates[need[1]].lib if need[1] is not None else None
        return ("M", local) if local in self.facts else ("X", need[0])

    def follow(self, path, scope, names, seen=None):
        """What a path such as crate::a::B leads to."""
        linker, defs = self.linker, self.facts[path].defs
        while scope >= 0 and defs[scope].form != "module":
            scope = defs[scope].parent
        rest = list(names)
        if rest and rest[0] == "crate":
            value = linker.module_name(path, "crate")
            rest.pop(0)
        elif rest and rest[0] in ("self", "super"):
            value = ("D", path, scope) if scope >= 0 else ("M", path)
            while rest and rest[0] in ("self", "super"):
                if rest.pop(0) == "super":
                    if value[0] == "D":
                        scope = defs[scope].parent
                        value = ("D", path, scope) if scope >= 0 else ("M", path)
                    else:
                        value = linker.module_name(value[1], "super::")
                if not value:
                    return None
        elif rest:
            head = rest.pop(0)
            value = self.crate_named(path, head) or (linker.member(("D", path, scope), head) if scope >= 0 else None) or linker.module_name(path, head, seen)
            if not value and self.home.get(path):            # before 2018, paths began at the crate
                root = self.home[path][0]
                value = linker.module_name(root, head, seen) if root != path else None
        else:
            value = None
        for name in rest:
            if value and value[0] == "D":
                value = self.namesake(value) or value
            if not value:
                return None
            if value[0] == "M":
                value = linker.module_name(value[1], name, seen)
            else:
                value = linker.member(value, name) or linker.member(value, name, call=True)
        return value

    def namesake(self, value):
        d = self.facts[value[1]].defs[value[2]]
        child = self.children.get((value[1], d.parent, d.name)) if d.kind == "function" else None
        return ("M", child) if child else None

    # -- the questions every language answers --------------------------------------------------
    def importing(self, path, imp, seen=None):
        if imp.module == "mod" or imp.module.startswith("mod "):
            child = self.children.get((path, imp.scope, imp.name))
            return ("M", child) if child else None
        names = [n for n in imp.module.split("::") if n]
        if imp.star:
            return self.follow(path, imp.scope, names, seen)
        value = self.follow(path, imp.scope, [*names, imp.name], seen)
        return value if value and value != UNKNOWN else self.follow(path, imp.scope, [*names, imp.name + "!"], seen) or value

    def outer_name(self, path, scope, name):
        return self.macro(path, scope, name) if name.endswith("!") else self.linker.module_name(path, name)

    def beyond(self, path, name, seen=None):
        if not name.endswith("!"):
            return self.crate_named(path, name)
        for imp in self.linker.imported[path].get((-1, name[:-1]), ()):              # pub(crate) use name;
            value = self.handed(path, imp, name, seen)
            if value:
                return value
        root, _, crate = self.home.get(path, (None, None, None))
        return self.best(self.exported.get((crate.folder, name)), path) if crate and path in (root, crate.lib) else None

    # -- macros: they have names of their own, and `macro_rules!` ones do not follow the rules of modules --------------
    def folder(self, path):
        crate = self.home[path][2]
        return crate.folder if crate else None

    def handed(self, path, imp, name, seen=None):
        """The macro that a `use` brings in, if it does bring one."""
        names = [n for n in imp.module.split("::") if n]
        return self.follow(path, imp.scope, [*names, imp.name + "!"], seen) if imp.name and not imp.star else None

    def macro(self, path, scope, name):
        """name!() without a path: from this file, a `use`, this package, or a crate that hands all of its macros on."""
        linker, defs = self.linker, self.facts[path].defs
        if name in linker.top[path]:
            return ("D", path, linker.top[path][name])
        while True:
            for imp in linker.imported[path].get((scope, name[:-1]), ()):
                value = self.handed(path, imp, name)
                if value:
                    return value
            if scope < 0:
                break
            scope = defs[scope].parent
        value = self.best(self.macros.get((self.folder(path), name)), path)
        if value:
            return value
        root = self.home[path][0]
        for imp in self.facts[root].imports:                                         # #[macro_use] extern crate x;
            other = self.crate_named(root, imp.name) if not imp.module and imp.name else None
            value = self.beyond(other[1], name) if other and other[0] == "M" else None
            if value:
                return value
        return linker.module_name(path, name)

    def best(self, found, path):
        """Of several macros with one name: from a module around this one, or else the closest."""
        if not found:
            return None
        around, up = set(), path
        while up and up not in around:
            around.add(up)
            up = self.home[up][1] if up in self.home else None
        return ("D", *max(found, key=lambda d: (d[0] in around, closeness(d[0], path), d[0])))

    def target_files(self, path, imp):
        if imp.module == "mod" or imp.module.startswith("mod "):
            return []                                        # says where a file belongs, not that it is used
        value = self.importing(path, imp)
        if value and value[0] in "MDI":
            return files_of(value)
        names = [n for n in imp.module.split("::") if n]
        return files_of(self.follow(path, imp.scope, names)) if names else []

    def external(self, path, imp):
        head = imp.module.split("::")[0] or imp.name
        value = self.crate_named(path, head) if head else None
        return value[1] if value and value[0] == "X" and value[1] not in STD else None

    def spell(self, imp):
        if imp.module == "mod" or imp.module.startswith("mod "):
            return f"mod {imp.name}"
        return "::".join(n for n in (imp.module, imp.name or "*") if n)

    def public(self, path, d):
        return d.sig.startswith("pub ") or d.form == "macro"

    def address(self, path):
        names, crate = [], self.home[path][2] if path in self.home else None
        while path in self.places:
            path, name = self.places[path]
            names.insert(0, name)
        return (crate.package if crate else "", path if not crate or path != crate.lib else "", "::".join(names))

    def at(self, address, name):
        if self._addresses is None:
            self._addresses = {self.address(p): p for p in sorted(self.facts, reverse=True)}
        path = self._addresses.get(address)
        return self.linker.module_name(path, name) if path else None

    def missing(self, path, imp):
        if imp.module == "mod" or imp.module.startswith("mod "):
            return (path, imp.scope, imp.name) not in self.children
        head = imp.module.split("::")[0]
        return head in ("crate", "self", "super") and not imp.level and self.importing(path, imp) is None
