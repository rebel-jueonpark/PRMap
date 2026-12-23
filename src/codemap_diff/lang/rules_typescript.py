"""How TypeScript and JavaScript imports are resolved: relative paths, tsconfig paths, workspace packages."""
from __future__ import annotations

import json
import posixpath
import re

from .rules import Rules, files_of, nearest

ENDINGS = (".ts", ".tsx", ".d.ts", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs")
SWAP = {".js": (".ts", ".tsx"), ".jsx": (".tsx",), ".mjs": (".mts",), ".cjs": (".cts",)}
NODE = frozenset(
    "assert async_hooks buffer child_process cluster console constants crypto dgram diagnostics_channel dns domain events fs http http2 https inspector module net os "
    "path perf_hooks process punycode querystring readline repl stream string_decoder sys timers tls trace_events tty url util v8 vm wasi worker_threads zlib test bun".split()
)
COMMENT = re.compile(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/', re.S)
TRAILING = re.compile(r",(\s*[}\]])")


def read_json(data: bytes) -> dict:
    """JSON as configuration files have it: with comments and trailing commas."""
    try:
        text = COMMENT.sub(lambda m: m[1] or "", data.decode("utf-8-sig", "replace"))
        found = json.loads(TRAILING.sub(r"\1", text))
        return found if isinstance(found, dict) else {}
    except ValueError:
        return {}


class TypeScriptRules(Rules):
    lang = "typescript"

    def prepare(self):
        self.files = self.linker.files
        self.found = {}
        self.projects, self.packages = {}, {}
        configs = self.linker.configs
        parsed = {p: read_json(b) for p, b in configs.items() if p.endswith(".json")}
        for p, data in sorted(parsed.items()):
            name = posixpath.basename(p)
            here = posixpath.dirname(p)
            if name == "package.json":
                if isinstance(data.get("name"), str) and "node_modules" not in p:
                    self.packages.setdefault(data["name"], {})[here] = data
            elif name in ("tsconfig.json", "jsconfig.json") or here not in self.projects:
                base, paths = self.paths_of(p, parsed)
                if paths or base is not None:
                    self.projects[here] = (base, paths)

    def paths_of(self, p, parsed, depth=0):
        """(baseUrl, [(pattern, targets)]) of a tsconfig, following extends."""
        data, here = parsed.get(p), posixpath.dirname(p)
        if data is None or depth > 5:
            return None, []
        options = data.get("compilerOptions") if isinstance(data.get("compilerOptions"), dict) else {}
        base, paths = None, []
        up = data.get("extends")
        for parent in up if isinstance(up, list) else [up] if isinstance(up, str) else []:
            if parent.startswith("."):
                target = posixpath.normpath(posixpath.join(here, parent))
                base, paths = self.paths_of(target if target in parsed else target + ".json", parsed, depth + 1)
        if isinstance(options.get("baseUrl"), str):
            base = self.join(here, options["baseUrl"])
        if isinstance(options.get("paths"), dict):
            root = base if base is not None else here
            paths = [(k, [self.join(root, t) for t in v if isinstance(t, str)]) for k, v in options["paths"].items() if isinstance(v, list)]
        return base, paths

    @staticmethod
    def join(a, b):
        path = posixpath.normpath(posixpath.join(a, b))
        return "" if path == "." else path

    def file(self, base):
        """The file a path without its ending stands for."""
        if base.startswith(".."):
            return None
        if base in self.linker.facts:
            return base
        stem, ending = posixpath.splitext(base)
        for other in SWAP.get(ending, ()):
            if stem + other in self.files:
                return stem + other
        for e in ENDINGS:
            if base + e in self.files:
                return base + e
        for e in ENDINGS:
            p = f"{base}/index{e}" if base else f"index{e}"
            if p in self.files:
                return p
        return None

    def find(self, path, module):
        here = posixpath.dirname(path)
        key = (here, module)
        if key not in self.found:
            self.found[key] = self._find(here, module)
        return self.found[key]

    def _find(self, here, module):
        if module.startswith("."):
            return self.file(self.join(here, module))
        folder = here
        while True:
            if folder in self.projects:
                base, paths = self.projects[folder]
                for pattern, targets in sorted(paths, key=lambda kv: -len(kv[0])):
                    head, star, end = pattern.partition("*")
                    if module == pattern or star and module.startswith(head) and module.endswith(end) and len(module) >= len(head) + len(end):
                        middle = module[len(head): len(module) - len(end)] if star else ""
                        for t in targets:
                            hit = self.file(posixpath.normpath(t.replace("*", middle, 1)))
                            if hit:
                                return hit
                hit = self.file(self.join(base, module)) if base is not None else None
                if hit:
                    return hit
                break
            if not folder:
                break
            folder = posixpath.dirname(folder)
        parts = module.split("/")
        for n in range(len(parts), 0, -1):
            known = self.packages.get("/".join(parts[:n]))
            if known:
                hits = (self.in_package(folder, known[folder], "/".join(parts[n:])) for folder in nearest(known, here + "/"))
                return next(filter(None, hits), None)
        return None

    def in_package(self, folder, data, rest):
        """The source file behind another package of the same repository."""
        exports, named = data.get("exports"), []
        if isinstance(exports, dict) and any(k.startswith(".") for k in exports):
            want, best = f"./{rest}" if rest else ".", ""
            for key, value in exports.items():
                head, star, end = key.partition("*")
                fits = key == want or star and len(want) >= len(head) + len(end) and want.startswith(head) and want.endswith(end)
                if fits and len(key) > len(best):
                    best, named = key, [(value, want[len(head): len(want) - len(end)] if star else "")]
        elif not rest:
            named.append((exports, ""))
        if not rest:
            named += [(data.get(k), "") for k in ("source", "types", "module", "main")]
        tries = []
        while named:
            e, middle = named.pop(0)
            if isinstance(e, dict):
                named = [(x, middle) for x in e.values()] + named
            elif isinstance(e, list):
                named = [(x, middle) for x in e] + named
            elif isinstance(e, str):
                e = posixpath.normpath(e.replace("*", middle))
                for built in ("dist/", "lib/", "build/", "out/"):
                    if e.startswith(built):                  # built/types/a.d.ts comes from src/a.ts, a.ts or, in a workspace, ../a.ts
                        parts = re.sub(r"(\.d)?\.[cm]?[jt]sx?$", "", e[len(built):]).split("/")
                        for k in range(min(len(parts), 3)):
                            source = "/".join(parts[k:])
                            tries += [f"src/{source}", source, *([f"../{source}"] if len(parts) - k > 1 else [])]
                tries.append(e)
        tries += [f"src/{rest}", rest] if rest else ["src/index", "index", "src/main"]
        for t in tries:
            hit = self.file(self.join(folder, t))
            if hit:
                return hit
        return None

    def importing(self, path, imp, seen=None):
        target = self.find(path, imp.module)
        if target is None or target not in self.linker.facts:
            return None if imp.module.startswith(".") or self.inside(path, imp.module) else ("X", f"{imp.module}.{imp.name}" if imp.name else imp.module)
        if imp.star or imp.name is None:
            return ("M", target)
        if imp.name == "module.exports":
            return self.linker.module_name(target, "default", seen) or ("M", target)
        return self.linker.module_name(target, imp.name, seen)

    def inside(self, path, module):
        return module in self.packages or any(module.startswith(p + "/") for p in self.packages)

    def target_files(self, path, imp):
        target = self.find(path, imp.module)
        if target is None:
            return []
        if imp.star or imp.name in (None, "module.exports"):
            return [target]
        value = self.importing(path, imp)
        found = files_of(value) if value and value[0] != "I" else []
        return found or [target]

    def external(self, path, imp):
        module = imp.module
        if module.startswith((".", "/", "node:", "#", "virtual:", "data:", "http:", "https:")) or self.find(path, module) or self.inside(path, module):
            return None
        parts = module.split("/")
        name = "/".join(parts[:2]) if module.startswith("@") and len(parts) > 1 else parts[0]
        if name in NODE or name in ("@", "~") or not name:
            return None
        return name

    def missing(self, path, imp):
        if not imp.module.startswith("."):
            return False
        target = self.find(path, imp.module)
        if target is None:
            wanted = self.join(posixpath.dirname(path), imp.module.split("?")[0])
            return not wanted.startswith("..") and wanted not in self.files and not any(f"{wanted}{e}" in self.files for e in (".json", ".vue", ".svelte", ".node", ".css"))
        if imp.name in (None, "module.exports", "default") or target not in self.linker.facts or self.linker.facts[target].error:
            return False
        return self.importing(path, imp) is None and not self.open_ended(target)

    def spell(self, imp):
        return f"{imp.name} ({imp.module})" if imp.name and imp.name != "module.exports" else imp.module

    def public(self, path, d):
        return d.sig.startswith("export ") or any(kind == "export" and name == d.name for kind, name, _ in self.linker.facts[path].uses)

    def open_ended(self, target, depth=0):
        """Whether a module passes on names that cannot be listed."""
        for imp in self.linker.stars.get(target, ()):
            inner = self.find(target, imp.module)
            if inner is None or inner not in self.linker.facts or depth > 4 or self.open_ended(inner, depth + 1):
                return True
        return False
