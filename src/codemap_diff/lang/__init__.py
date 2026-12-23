"""Which adapter reads which file."""
from __future__ import annotations

from importlib import import_module

from .rules import PythonRules

EXTENSIONS = {".py": "python", ".pyi": "python"}
ADAPTERS = {"python": "python"}
RULES = {"python": PythonRules}
CONFIGS = {"go.mod", "Cargo.toml", "package.json", "tsconfig.json", "jsconfig.json"}
_loaded: dict[str, object] = {}


def language_of(path: str) -> str | None:
    dot = path.rfind(".")
    return EXTENSIONS.get(path[dot:].lower()) if dot > path.rfind("/") else None


def is_config(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return name in CONFIGS or (name.startswith("tsconfig.") and name.endswith(".json"))


def parse(path: str, src: bytes, keep: bool = False):
    lang = language_of(path)
    module = _loaded.get(lang)
    if module is None:
        module = _loaded[lang] = import_module(f".{ADAPTERS[lang]}", __package__)
    return module.parse(path, src, keep)
