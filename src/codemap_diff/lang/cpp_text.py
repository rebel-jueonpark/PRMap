"""C, C++ and CUDA text as the parser gets it.

Macros are not expanded, so words that only make sense after expansion are blanked out before parsing.
Lengths stay the same: every position still points at the original text.

The patterns begin with a plain character wherever they can, a line with the \\n in front of it: that is what makes them fast.
"""
from __future__ import annotations

import re
from functools import lru_cache, partial

from tree_sitter import Language, Parser, Query, QueryCursor

CAPS = rb"(?:[A-Z][A-Z0-9_]{2,}|[A-Z]\w*_API)"
ARGS = rb"(?:[ \t]*\((?:[^()\n]|\([^()\n]*\))*\))?"
AFTER = re.compile(                                                               # void f() const FOO(mutex) {
    rb"\)(?:\s*(?:const|noexcept|override|final)\b)*\s*(?<!\n)((?:\b" + CAPS + ARGS + rb"[ \t]*)+)"
    rb"(?=\s*(?:[{;]|:(?!:)|override\b|final\b|const\b|noexcept\b|->|=[ \t]*(?:0|default|delete)))"
)
BODY = re.compile(rb"(?:\)|\b(?:const|noexcept|override|final))\s*$")               # what stands in front of the { of a function
HEAD = re.compile(rb"(?:(?<!\w)(?!(?:if|constexpr|for|while|switch|return|catch|sizeof|else|case)\s*$)([A-Za-z_]\w*)|[)>\]]|\boperator\s*\S{1,3})\s*$")    # what stands in front of the ( of a function
BLANK = [
    re.compile(rb"(__attribute__[ \t]*\(\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)\))"),
    re.compile(rb"(__(?<!\w__)(?:(?:global|device|host|forceinline|shared|constant|managed|noinline|restrict)__|launch_bounds__\((?:[^()\n]|\([^()\n]*\))*\)|forceinline|restrict|cdecl|stdcall|fastcall|vectorcall))(?!\w)"),
    re.compile(rb"\*[ \t]*(" + CAPS + rb"|restrict)(?=\s+[A-Za-z_])"),            # const int* FOO_RESTRICT a
    re.compile(rb"\b(?:void|char|int|long|short|unsigned|float|double|bool|size_t)[ \t]+(" + CAPS + rb")(?=\s*\*+\s*\w+[ \t]*\()"),    # void FOO_NOTHROW *f(
    re.compile(rb"[A-Z]_OF(\([\w ]+\))(?=[ \t]*\*)"),                             # STACK_OF(X509) *names
    re.compile(rb"\b(?:class|struct|union|enum(?:[ \t]+(?:class|struct))?)((?:[ \t]+" + CAPS + ARGS + rb")+)(?=\s+[A-Za-z_][\w:]*(?:[ \t]*<[^;{}\n]*>)?\s*(?:final\b\s*)?[:{])"),
    re.compile(rb"\n(?:[^\n;{}]*\]\])?[ \t]*(?:(?:static|inline|extern|constexpr|virtual|explicit|friend)[ \t]+)*(" + CAPS + ARGS + rb"(?:[ \t]+" + CAPS + ARGS
               + rb")*)(?=[ \t]+(?:[A-Za-z_][\w:]*(?:<[^;(){}\n]*>)?[ \t*&]+)*[A-Za-z_][\w:]*(?:<[^;(){}\n]*>)?(?:[ \t*&]+|[ \t*&]*\r?\n[ \t]*)~?[A-Za-z_][\w:~]*[ \t]*\()"),
    AFTER,
    re.compile(rb"\n[ \t]*(?:[A-Za-z_][\w:]*[ \t*&]+)?(" + CAPS + rb")(?=[ \t]+(?:[A-Za-z_]\w*[ \t]*(?:<[^;(){}\n]*>)?::)*([A-Za-z_]\w*)[ \t]*(?:<[^;(){}\n]*>)?::~?(?:\2|[a-z_]\w*)\()"),
    re.compile(rb"\n[ \t]*(" + CAPS + rb")(?=[ \t]+(?:explicit[ \t]+)?\w+\((?:[^(){};]|\((?:[^(){};]|\([^(){};]*\))*\)|\{\})*\)(?:\s*noexcept(?:\([^()]*\))?)?\s*:\s*[A-Za-z_][\w:]*(?:<[^;(){}]*>)?\s*[({])"),
    re.compile(rb"[ \t](?<=\w[ \t])[ \t]*([A-Z0-9_]*GUARDED_BY\([^()\n]*\))"),
    re.compile(rb'\n[ \t]*[A-Z][A-Z0-9_]+\(([ \t]*"(?:[^"\\\n]|\\.)*"(?:[^{};()"]|"(?:[^"\\\n]|\\.)*")*)\)\s*\{'),       # TEST_CASE("name", "tag") {
    re.compile(rb"(?:=|\(|\?|r(?<!\wr)eturn)\s*(" + CAPS + rb")(?=\([A-Za-z_]\w*\)[ \t]*\{)"),        # x = FOO_LITERAL(Type){ 1, 2 }
    re.compile(rb"[,:]\s*(" + CAPS + rb")(?=\([A-Za-z_]\w*\)[ \t]*\{[^{}\n]*\}\s*[;),:])"),    # .. but not X::X(int a) : BASE(a) {
    re.compile(rb"\}[ \t]*(" + CAPS + ARGS + rb")(?=[ \t]*\{)"),                  # } FOO_CATCH {
    re.compile(rb"\n[ \t]*(" + CAPS + rb":)(?=[ \t]*\r?\n)"),                      # FOO_PRIVATE:
    re.compile(rb"\n[ \t]*(" + CAPS + rb"[ \t]*\([^()\n]*\))(?=[ \t]*\r?\n[ \t]*#[ \t]*undef\b)"),       # enum { FOO_MAP(XX) and then #undef XX
    re.compile(rb"\b(?:struct|union|enum)\b[^;{}()]*\{\s*(" + CAPS + rb"[ \t]*\([^()\n]*\))(?=\s*[}#])"),     # union any { FOO_MAP(XX) };
    re.compile(rb"(<<<(?:[^>;]|>(?!>>))*>>>)"),                      # kernel<<<grid, block>>>(args)
]
AROUND = re.compile(                                                              # FOO_DEPRECATED(int f(int n), "use g");  and  int f FOO_ARGS((int n));
    rb"\n[ \t]*(" + CAPS + rb"[ \t]*\()(?!\s*(?:return|new|throw|delete|else|case|goto|co_\w+|not|sizeof|typeid)\b)(?=[\w\s*&:<>,\[\]]*[\w*&>][\s*&]+\w+\s*\([^;{}]{0,3000};)"
    rb"|\w[ \t]+(_*[A-Z][A-Z_]*[ \t]*\()(?=\([^;{}]{0,3000}\)\s*\)\s*;)"
)
DEFINE = re.compile(rb"\n[ \t]*#[ \t]*define\b(?:\\\r?\n|[^\n])*")
OWN = re.compile(rb"\n[ \t]*#[ \t]*define[ \t]+([a-z_]\w*)(?![\w(])[ \t]*([^\n]*)")
BESIDE = re.compile(rb"(?:(\w+)|__attribute__[ \t]*\(\([^\n]*?\)\)|__declspec[ \t]*\([^\n]*?\))[ \t]*")
KNOWN = {b"static", b"inline", b"extern", b"__inline", b"__inline__", b"__forceinline", b"__restrict", b"__restrict__", b"__extension__"}
ALONE = re.compile(rb"\n[ \t]*((?:[A-Z_]*(?:BEGIN|END|NAMESPACE)[A-Z0-9_]*|Q_OBJECT|Q_GADGET)(?:\([^()\n]*\))?)[ \t]*(?://[^\n]*)?(?=\r?\n)")
FIELDS = re.compile(                                                              # struct uv_tcp_s { UV_HANDLE_FIELDS };  and  FOO_TRY { .. } FOO_CATCH
    rb"\n[ \t]*(" + CAPS + rb"(?:[ \t]*(?:/\*[^\n]*?\*/|//[^\n]*)?\r?\n[ \t]*" + CAPS + rb")*)"
    rb"(?=[ \t]*(?:/\*[^\n]*?\*/|//[^\n]*)?\r?\n(?!\s*~?[\w:]+[ \t]*\()|\s*\{)"
)
EXTERN_C = re.compile(rb'\s*(?:extern\s*"C"\s*\{|\})\s*')
DIRECTIVE = re.compile(rb"\n[ \t]*#[ \t]*(if|ifdef|ifndef|elif|elifdef|elifndef|else|endif)\b(?:\\\r?\n|[^\n])*")
REMARK = re.compile(rb"//[^\n]*|/\*.*?\*/", re.S)
UNFINISHED = re.compile(rb"(?:[,(=|&+?]|<<|\)\s*:|\breturn)$")         # an expression or a list that goes on
GOES_ON = re.compile(rb"else\b|\|\||&&|<<|[|^%=<>?.,)\]]|/(?![/*])|[+-](?![+-])|:(?!:)")     # what no statement starts with
STOPS = re.compile(rb"[;{}:,]$|(?:^|\n)[ \t]*" + CAPS + ARGS + rb"$")                       # where one can end, or a FOO(x) alone on its line
QUIET = rb"//[^\n]*|/\*.*?\*/|R(?<!\wR)\"(?P<end>[^()\\\s]*)\(.*?\)(?P=end)\"|\"(?:[^\"\\\n]|\\.)*\"|'(?<![0-9a-fA-F]')(?:[^'\\\n]|\\.)+'|\n[ \t]*#[ \t]*(?P<directive>\w*)(?:\\\r?\n|[^\n])*"
BRACES = re.compile(QUIET + rb"|n(?<!\wn)amespace(?:\s+(?P<name>[\w:]+))?\s*(?P<opens>\{)|\{|\}", re.S)
QUIET = re.compile(QUIET, re.S)                                                   # text whose braces do not count
ASM = re.compile(rb"\b(?:asm|__asm__|__asm)\b(?=[\s\w]*\()")
LEADING = re.compile(rb"\s*(?:(else)\b|(" + CAPS + ARGS + rb")[ \t]*\r?\n\s*[^\s;{}])")     # FOO_IF (x) { .. } else { .. }  and  FOO(1) on the line above a function
RETURNS = re.compile(rb"->\s*decltype\s*(\()")
CALL = re.compile(rb"\b(?!(?:if|for|while|switch|return|catch|sizeof|alignof|decltype|defined)\b)([A-Za-z_]\w*)[ \t]*(\()")
TYPE = re.compile(                                                                # an argument that only a macro can take
    rb"\s*(?:(?:const|volatile|unsigned|signed|long|short|int|char|float|double|bool|void|s?size_t|ptrdiff_t|u?int(?:8|16|32|64|max|ptr)_t)\b\s*)+(?:\s|[*&]|\bconst\b)*"
    rb"|\s*(?:const\s+)?(?:struct|union|enum|class|typename)\s+[A-Za-z_][\w:]*(?:<[^()]*>)?(?:\s|[*&]|\bconst\b)*"
    rb"|\s*(?:const\s+)?[A-Za-z_][\w:]*(?:<[^()]*>)?(?:\s|\bconst\b)*[*&](?:\s|[*&]|\bconst\b)*"
)
TYPED = re.compile(rb"\b(" + CAPS + rb")[ \t]*(\()(?=[^;{}]{0,300}?(?:\b(?:unsigned|long|short|int|char|float|double|bool|void|\w+_t)|\b(?:struct|union|enum|class)\s+\w+|\w\s*\*|const)\s*\**\s*[,)])")
DECLARED = re.compile(rb"(?<!\breturn)(?<!\belse)(?<=[\w>*&])\s*$")                # int f(  and  T* f(  and not  return f(
NEVER = re.compile(rb"\s*#[ \t]*if[ \t]+0\b"), re.compile(rb"\s*#[ \t]*(?:ifdef[ \t]+|if[ \t]+defined[ \t]*\(?[ \t]*)__cplusplus\b(?![^\n]*(?:&&|\|\|))")


def prepared(src: bytes, plain_c: bool) -> bytes:
    text = b"\n" + src
    for find in (inside, own, alone, around, *(partial(beside, pattern) for pattern in BLANK), fields, partial(conditions, plain_c)):
        text = without(text, find(text))                                          # each step reads what the ones before it left
    return (without(text, given_types(text), b"0") if TYPED.search(text) else text)[1:]


def without(text: bytes, spans, filler: bytes = b" ") -> bytes:
    out = None
    for a, b in spans:
        out = out or bytearray(text)
        out[a:b] = re.sub(rb"[^\n]", filler, out[a:b])
    return text if out is None else bytes(out)


def inside(src: bytes):
    """Comments inside of a long #define: for the grammar it would end there."""
    for m in DEFINE.finditer(src) if b"\\\n" in src or b"\\\r" in src else ():
        if b"/*" in m[0] and b"\n" in m[0][1:]:
            yield from ((m.start() + c.start(), m.start() + c.end()) for c in re.finditer(rb"/\*.*?\*/", m[0], re.S))


def own(src: bytes):
    """Words that the file itself makes to stand beside a declaration: #define api_inline static inline"""
    words, others = set(), set()
    for m in OWN.finditer(src):
        rest = BESIDE.sub(lambda w: b"" if w[1] is None or w[1] in KNOWN or w[1] in words else w[0], m[2].split(b"//")[0].split(b"/*")[0])
        (others if rest.strip() else words).add(m[1])
    words = [w for w in words - others if src.count(w) > 1]
    if words:
        for m in re.finditer(rb"\b(?:" + b"|".join(sorted(words)) + rb")\b", src):
            if src[src.rfind(b"\n", 0, m.start()) + 1: m.start()].lstrip()[:1] != b"#":
                yield m.span()


def around(src: bytes):
    """Macros around a declaration, or around its parameters."""
    for m in AROUND.finditer(src):
        a, b = m.span(m.lastindex)
        args = arguments(src, b - 1)
        if args and src[args[0][0]: args[0][1]].rstrip()[-1:] == b")" and src[args[-1][1] + 1:].lstrip()[:1] == b";" and (m[1] or len(args) == 1):
            yield a, b
            yield args[0][1], args[-1][1] + 1


def alone(src: bytes):
    """FOO_BEGIN_NAMESPACE on a line of its own."""
    return (m.span(1) for m in ALONE.finditer(src))


def beside(pattern: re.Pattern, src: bytes):
    """Macros beside the words of a declaration. Those in a #define stay: with nothing left in it, it would take in the next line."""
    for m in pattern.finditer(src):
        a, b = m.span(1)
        if a < b and src[src.rfind(b"\n", 0, a) + 1:a].lstrip()[:1] != b"#" and (pattern is not AFTER or is_head(src, m.start(), a)):
            yield a, b


def given_types(src: bytes):
    """The types among the arguments of a macro: a call can take no FOO(int, x), but a number does as well for it."""
    quiet = quieted(src)
    classes = set(re.findall(rb"\b(?:class|struct)\s+(" + CAPS + rb")\b", quiet))   # class RGB { RGB(int, int); }
    for m in TYPED.finditer(quiet):
        args = arguments(quiet, m.start(2)) if m[1] not in classes else ()
        types = [arg for arg in args if is_type(src, *arg)]
        if types and quiet[args[-1][1] + 1: args[-1][1] + 200].lstrip()[:1] != b"{" and not DECLARED.search(quiet, max(quiet.rfind(b"\n", 0, m.start()) + 1, m.start() - 200), m.start()):
            yield from types


def fields(src: bytes):
    for m in FIELDS.finditer(src):
        if QUIET.sub(b" ", src[max(0, m.start() - 300): m.start()]).rstrip()[-1:] in (b";", b"{", b"}"):
            yield m.span(1)


def is_head(src: bytes, at: int, then: int) -> bool:
    """Whether the ) at this place ends the parameters of a function: `if (x) FOO(y);` and `(int) FOO(y)` do not."""
    line, depth = src[src.rfind(b"\n", 0, at) + 1:at], 0
    if b"//" in line or line.lstrip()[:1] in (b"#", b"*"):                    # in a comment or a directive
        return False
    for i in range(at, max(-1, at - 3000), -1):
        depth += (src[i] == 41) - (src[i] == 40)
        if not depth:
            word = HEAD.search(src, max(0, i - 80), i)
            return word is not None and not (b"\n" in src[at:then] and word[1] and word[1].isupper())      # FOO(x) alone on its line
    return False


class Condition:
    """An #if up to its #endif."""

    def __init__(self, at: tuple[int, int], never: bool, inside: bool):
        self.lines = [at]                                                         # #if, #else, #endif
        self.opened = [0]                                                         # what each branch leaves open: 1000 for a {, 1 for a (
        self.never = never                                                        # the first branch is not compiled
        self.inside = inside                                                      # it stands in the middle of an expression
        self.cut = False                                                          # a branch starts or ends in the middle of a statement


def conditions(plain_c: bool, src: bytes):
    """The grammar wants whole statements inside of an #if. Where it stands in the middle of a statement, or the braces in it do not
    pair up, only its first branch is read, or else the text after it could not be. Yields what to leave out."""
    stack, at, linked, inner = [], 0, 0, False
    for m in DIRECTIVE.finditer(src):
        begins, ends = m[1].startswith(b"if"), m[1] == b"endif"
        if stack:
            top, part = stack[-1], QUIET.sub(b" ", src[at:m.start()]).strip()
            top.opened[-1] += 1000 * (part.count(b"{") - part.count(b"}")) + part.count(b"(") - part.count(b")")
            if part and (not inner and GOES_ON.match(part) or not begins and not STOPS.search(part)):
                top.cut = True
        at, inner = m.end(), ends
        if begins:
            before = REMARK.sub(b" ", src[max(0, m.start() - 600): m.start()]).rstrip()
            never = any(p.match(m[0]) for p in NEVER[:1 + plain_c])
            stack.append(Condition(m.span(), never, UNFINISHED.search(before) is not None))
            continue
        if not stack:
            continue
        top.lines.append(m.span())
        if not ends:
            top.opened.append(0)
            continue
        stack.pop()
        never, lines, opened = top.never, top.lines, top.opened
        if opened[0] and len(opened) == 1 and b"__cplusplus" in src[slice(*lines[0])] and (opened[0] > 0 or linked):
            if EXTERN_C.fullmatch(REMARK.sub(b"", src[lines[0][1]: lines[1][0]])):                  # extern "C" { and its }
                never, linked = True, linked + opened[0]
        kept = never and len(opened) > 1
        cut = top.cut or GOES_ON.match(REMARK.sub(b"", src[at: at + 300]).lstrip()) is not None
        if never or top.inside or any(opened) or cut and (len(opened) == 1 or lines[-1][0] - lines[1][1] < 5000):      # half a file is too much for one statement
            yield lines[0][0], lines[never][1]
            if len(lines) > never + 1:
                yield lines[never + 1][0], lines[-1][1]
        if stack:
            stack[-1].opened[-1] += 0 if never and not kept else opened[kept]


def parse_closed(parser: Parser, text: bytes, turns: int = 6):
    """The syntax tree, and whether something had to be left out for it.

    Where the parser loses its way inside of a function, that function does not end at its last brace, and takes in the code
    after it. What the parser stumbled over is mostly a macro that is given a type or a keyword. It is left out there, and the
    file is parsed again. Of all these trees, the one is read in which most functions stand between the braces around them."""
    turns = min(turns, max(3, 12_000_000 // len(text or b" ")))                   # a file of many megabytes gets fewer
    first = best = root = parser.parse(text).root_node
    most = -1
    for turn in range(turns + 1 if root.has_error else 0):
        braces = Braces(text)
        functions, bodies = braces.places(parser.language, root)
        better = braces.closer(root, bodies, turn > turns - 2) if root.has_error and turn < turns else text
        if turn or better != text:
            found = braces.right(functions, bodies)
            if found >= most:
                best, most = root, found
        if better == text:
            break
        text, root = better, parser.parse(better).root_node
    return best, best is not first


@lru_cache
def places(language: Language) -> Query:
    return Query(language, "(function_definition type: (_)) @function [(compound_statement) (field_declaration_list) (declaration_list)] @body")


class Braces:
    """The braces of a text, apart from what a parser makes of it."""

    def __init__(self, text: bytes):
        self.text, self.quiet = text, quieted(text)
        self.closed, left = {}, []                                                # where a { is, and where its } ends
        for m in re.finditer(rb"[{}]", self.quiet):
            if m[0] == b"{":
                left.append(m.start())
            elif left:
                self.closed[left.pop()] = m.end()

    @staticmethod
    def places(language: Language, root) -> tuple[list[int], list[tuple[int, int]]]:
        """Where the functions of a tree start, and from where to where the bodies in it go."""
        found = QueryCursor(places(language)).captures(root)
        return sorted(n.start_byte for n in found.get("function", ())), sorted((n.start_byte, n.end_byte) for n in found.get("body", ()))

    def right(self, functions: list[int], bodies: list[tuple[int, int]]) -> int:
        """How many functions the tree puts between the braces that are around them."""
        return sum(a == b for a, b in zip(innermost(bodies, functions), innermost(sorted(self.closed.items()), functions)))

    def lost(self, bodies: list[tuple[int, int]]):
        """Bodies of functions that the tree does not have."""
        known, end = {a for a, _ in bodies}, 0
        for a, b in sorted(self.closed.items()):
            if a >= end and BODY.search(self.quiet, max(0, a - 80), a):
                end = b
                if a not in known:
                    yield a, b

    def closer(self, root, bodies, last: bool) -> bytes:
        """The text without the first thing that each body that ends in the wrong place stumbled over."""
        text, wrong, todo = self.text, [], [root]
        while todo:
            node = todo.pop()
            todo += (c for c in node.children if c.has_error)
            if node.type in ("compound_statement", "field_declaration_list"):
                end = self.closed.get(node.start_byte, node.end_byte)
                if end != node.end_byte:
                    wrong.append((node.start_byte, end, node.end_byte))
        wrong.sort()
        for (a, b, end), after in zip(wrong, [*wrong[1:], (len(text),)]):
            if after[0] < b:                                                      # the reason is further inside
                continue
            better = text
            for at in () if last else errors(root, a, b):
                better = eased(text, self.quiet, at, b - 1)
                if better != text:
                    break
            if better == text and end > b:                                        # its name stays, and what comes after it is read
                better = without(text, [(a + 1, b - 1)])
            text = better
        for a, b in self.lost(bodies):
            text = next((better for better in (eased(text, self.quiet, at, b - 1) for at in errors(root, a, b)) if better != text), text)
        return text


def quieted(text: bytes) -> bytes:
    """The text without comments, literals and directives, at the same positions."""
    return QUIET.sub(lambda m: (b" " if m["directive"] is None else b"\n").ljust(len(m[0])), b"\n" + text)[1:]


def innermost(spans: list[tuple[int, int]], at: list[int]) -> list[int]:
    """For each place the start of the innermost span around it, or -1. Both lists are sorted."""
    out, around, i = [], [], 0
    for place in at:
        while i < len(spans) and spans[i][0] < place:
            while around and around[-1][1] <= spans[i][0]:
                around.pop()
            around.append(spans[i])
            i += 1
        while around and around[-1][1] <= place:
            around.pop()
        out.append(around[-1][0] if around else -1)
    return out


def eased(text: bytes, quiet: bytes, at: int, until: int) -> bytes:
    """The text without what does not fit in the statement at this place."""
    start = 1 + max(quiet.rfind(c, 0, at) for c in (b";", b"{", b"}"))
    end = end_of(quiet, start, until)
    if not text[start:end].strip():                                               # done already
        return text
    leading = LEADING.match(quiet, start, end)
    if leading:
        return without(text, [leading.span(leading.lastindex)])
    returns = RETURNS.search(quiet, start, end)
    if returns and arguments(quiet, returns.start(1)):
        return without(text, [(returns.start(), arguments(quiet, returns.start(1))[-1][1] + 1)])
    if ASM.search(quiet, start, end) and ASM.search(text, start, end):
        return without(text, ((m.start(), end_of(quiet, m.start(), len(quiet))) for m in ASM.finditer(quiet)))
    calls = [(m, arguments(quiet, m.start(2))) for m in CALL.finditer(quiet, start, end)]
    names = {m[1] for m, args in calls if any(is_type(text, *arg) for arg in args) and not DECLARED.search(quiet, start, m.start())}
    if names:                                                                     # foo(int, x), here and everywhere else
        spans = [arg for m in CALL.finditer(quiet) if m[1] in names for arg in arguments(quiet, m.start(2)) if is_type(text, *arg)]
        return without(text, spans, b"0")
    better = without(text, ((args[0][0], args[-1][1]) for _, args in calls if args))
    return better if better != text else without(text, [(start, end)])


def is_type(text: bytes, a: int, b: int) -> bool:
    return b - a < 200 and TYPE.fullmatch(text, a, b) is not None


def errors(root, a: int, b: int):
    """Where the parser lost its way between these places."""
    todo = [root]
    while todo:
        node = todo.pop()
        if (node.is_error or node.is_missing) and a <= node.start_byte < b:
            yield node.start_byte
        todo += [c for c in node.children if c.has_error and c.start_byte < b and c.end_byte >= a][::-1]


def end_of(quiet: bytes, a: int, b: int) -> int:
    """The end of the statement that starts here."""
    depth = 0
    for m in re.compile(rb"[()\[\]{};]").finditer(quiet, a, b):
        if depth <= 0 and m[0] in b"{};":
            return m.start()
        depth += (m[0] in b"([{") - (m[0] in b")]}")
    return b


def arguments(quiet: bytes, at: int) -> list[tuple[int, int]]:
    """Where the arguments behind the ( at this place are, or nothing if it is not closed."""
    depth, a, out = 0, at + 1, []
    for m in re.compile(rb"[()\[\]{},]").finditer(quiet, at, at + 20000):
        if m[0] in b"([{":
            depth += 1
        elif m[0] in b")]}":
            depth -= 1
            if not depth:
                return [*out, (a, m.start())]
        elif depth == 1:
            out.append((a, m.start()))
            a = m.end()
    return []
