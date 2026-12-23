"""Which adapter reads which file."""
from __future__ import annotations

from importlib import import_module

from .rules import PythonRules
from .rules_cpp import CppRules
from .rules_go import GoRules
from .rules_java import JavaRules
from .rules_rust import RustRules
from .rules_typescript import TypeScriptRules

EXTENSIONS = {
    ".py": "python", ".pyi": "python",
    **dict.fromkeys((".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"), "typescript"),
    ".go": "go", ".java": "java", ".rs": "rust",
    **dict.fromkeys((".c", ".h", ".cc", ".cpp", ".cxx", ".c++", ".hh", ".hpp", ".hxx", ".h++", ".ipp", ".inl", ".tpp", ".cu", ".cuh"), "cpp"),
}
ADAPTERS = {"python": "python", "typescript": "typescript", "go": "go", "java": "java", "rust": "rust", "cpp": "cpp"}
RULES = {"python": PythonRules, "typescript": TypeScriptRules, "go": GoRules, "java": JavaRules, "rust": RustRules, "cpp": CppRules}
CONFIGS = {"go.mod", "Cargo.toml", "package.json", "tsconfig.json", "jsconfig.json"}
_loaded: dict[str, object] = {}


LABELS = dict.fromkeys((".js", ".jsx", ".mjs", ".cjs"), "javascript") | {".c": "c"}      # shown as languages of their own


def label_of(path: str, plain_c: bool = False) -> str | None:
    """The language people would name for a file. `plain_c`: the headers belong to C, not to C++."""
    ending = path[path.rfind("."):].lower()
    return "c" if plain_c and ending == ".h" else LABELS.get(ending) or language_of(path)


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
