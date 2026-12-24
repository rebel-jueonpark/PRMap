"""What one source file says about itself, before anything is linked across files.

Every language adapter turns a syntax tree into a `Facts` object. Nothing here is
language specific, so linking (`link.py`) and comparing (`compare.py`) are written once.

Expressions are kept as small tuples:

    ("n", name)            a name
    ("a", expr, attr)      member access; expr may be None when the receiver is not a simple path
    ("c", expr)            the result of calling expr; a third part holds the types it is given, as in make<Foo>()
    ("p", expr)            what expr points to: *x in C++, and the x of x->name
    ("i", expr)            an element of expr (subscript, or the loop variable over expr)
    ("o", (expr, ...))     any one of these (x or y, a if c else b, unions)
    ("g", expr, (args,))   a generic type, such as list[Foo]
    ("t", type)            a value declared or cast to a type
    ("l", expr)            a list whose elements are expr
    ("v", expr)            as a type: whatever type the value expr has (typeof x)
    ("@", type, path, scope)   a type as it is meant at that place; only made while linking

Bindings say what a local name or an attribute stands for: ("t", type), ("v", value),
("e", iterable), ("s", None) for the receiver, ("S", None) for the receiver's class,
("A", type) for a short name of a type, ("T", (n,)) for parameter n of a template,
("B", (n, kind, expr)) for part n of something that is bound like ("v", ..) or ("e", ..), and
("?", None) for a local name about which nothing is known (it still hides outer names).
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field


@dataclass(slots=True)
class Param:
    name: str
    kind: str            # "pos" | "posonly" | "kw" | "*" | "**"
    default: bool
    type: str = ""


@dataclass(slots=True)
class Def:
    name: str
    kind: str            # "class" | "function" | "method"
    parent: int          # index into Facts.defs, or -1 for the file itself
    line: int
    end: int
    sig: str
    doc: str = ""
    params: list[Param] | None = None
    returns: tuple | None = None                    # type expression; for a class written in parts, the type a part belongs to
    bases: list = field(default_factory=list)       # type expressions
    base_text: list[str] = field(default_factory=list)
    marks: tuple[str, ...] = ()                     # decorators and modifiers, as written
    body: str = ""                                  # hash of the code without comments or docs
    variants: list[str] = field(default_factory=list)  # every signature, when a name is defined twice
    size: int = 0                                   # number of words in the body
    code: str = ""                                  # its code without comments, only kept for changed files
    form: str = ""                                  # what a "class" really is: struct, interface, trait, enum, type, namespace, part
    space: str = ""                                 # C++ namespace or Rust inline module it stands in


@dataclass(slots=True)
class Import:
    scope: int
    module: str
    name: str | None     # None: the module itself is bound
    alias: str | None    # the local name; None when nothing is bound
    level: int = 0       # leading dots of a relative Python import; 1 for a C include in quotes
    line: int = 0
    typing: bool = False  # only needed by the type checker
    star: bool = False
    reexport: bool = False


@dataclass(slots=True)
class Facts:
    path: str
    lang: str
    loc: int = 0
    doc: str = ""
    package: str = ""                                # Java package, Go package, Rust module path
    defs: list[Def] = field(default_factory=list)
    imports: list[Import] = field(default_factory=list)
    calls: list[tuple] = field(default_factory=list)          # (scope, expr, (lines...))
    binds: dict[tuple[int, str], list] = field(default_factory=dict)
    attrs: dict[tuple[int, str], list] = field(default_factory=dict)  # (class, name) -> [(kind, expr, scope)]
    body: str = ""                                   # hash of the code outside every definition
    error: bool = False                              # the parser had to skip over something
    uses: list[tuple] = field(default_factory=list)  # (package name, member, line), where imports name whole packages


TEST = re.compile(
    r"(^|/)(tests?|__tests__|testing|testdata|spec|specs|e2e)/|(^|/)(test_[^/]*|conftest)\.py$|_test\.(py|go|cc|cpp|cxx)$|"
    r"\.(test|spec)\.[cm]?[jt]sx?$|(Test|Tests|TestCase|IT)\.java$|(^|/)tests?\.rs$|(^|/)[^/]*(_unittest|_tests?)\.(cc|cpp|cu|rs)$"
)


def is_test(path: str) -> bool:
    return bool(TEST.search(path))


SECTION = re.compile(
    r"^((args|arguments|parameters|params|returns?|raises|throws|yields|examples?|notes?|attributes|usage|see also|warnings?)\s*:?$|"
    r":(?!(?:[\w+-]+:)+`)\w+|[@\\](param|returns?|throws|brief\b(?!.)|see|since|example|code)|>>>|```|~~~|[-=~*#]{3,}|[-*•]\s|\d+[.)]\s|\.\. )", re.I
)


def first_paragraph(lines, limit: int = 220) -> str:
    """What a comment says first, on one line. A long text is cut after a sentence."""
    words = []
    for line in lines:
        line = line.strip()
        if not line or SECTION.match(line):
            if words:
                break
            continue
        words.append(line)
    text = " ".join(" ".join(words).split())
    if len(text) <= limit:
        return text
    ends = [m.end() for m in re.finditer(r"[.!?](?=\s)|[。！？]", text[:limit])]
    return text[:ends[-1]] if ends and ends[-1] > 30 else text[:limit].rsplit(" ", 1)[0] + "…"


PIECE = re.compile(
    r'''"{3}(?:[^"\\]|\\.|"(?!""))*"{3}|'{3}(?:[^'\\]|\\.|'(?!''))*'{3}|"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\]|\\.)*`|\n[^\S\n]*|\w+|[^\w\s]''', re.S
)


def normal(code: str, indented: bool = False) -> str:
    """Code without its layout: what a formatter changes does not count. `indented`: how far a statement is moved in does."""
    out, levels, depth, line = [], [], 0, ""
    for piece in PIECE.findall(code):
        if piece[0] == "\n":
            line = piece
            continue
        if line:
            if out and out[-1] == "\\":                      # the statement goes on in the next line
                out.pop()
            elif out and out[-1] == "," and piece in ")]}":
                out.pop()
            elif indented and not depth:
                while levels and levels[-1] > len(line):
                    levels.pop()
                if not levels or levels[-1] < len(line):
                    levels.append(len(line))
                out.append(f"\n{len(levels)}")
            line = ""
        depth += (piece in "([{") - (piece in ")]}")
        out.append(piece)
    return " ".join(out)


def digest(code: str) -> str:
    return hashlib.blake2b(code.encode("utf-8", "replace"), digest_size=8).hexdigest()


def one_line(data: bytes, limit: int = 2000) -> str:
    text = " ".join(data.decode("utf-8", "replace").split())
    text = text.replace("( ", "(").replace(" )", ")").replace(",)", ")").replace("[ ", "[").replace(" ]", "]")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def decoded(raw: bytes) -> str | None:
    """Text in UTF-8, or in CP949 as older sources and names from Korean Windows are."""
    for encoding in ("utf-8", "cp949"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            pass
    return None


def readable(path: bytes) -> str:
    """A path as text. Git and Linux only keep bytes, so each part of it may be in another encoding."""
    return "/".join(p.decode("utf-8", "backslashreplace") if (text := decoded(p)) is None else text for p in path.split(b"/"))
