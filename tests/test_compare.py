"""What a comparison says about a change. The two versions stand in each test."""
import json

from conftest import compared, diff, finding, what

from codemap_diff.markdown import markdown

UTIL = '''
    def load(path):
        """Reads."""
        with open(path) as f:
            lines = [line.strip() for line in f if line and not line.startswith("#")]
        return dict(line.split("=", 1) for line in lines)

    def save(path, data):
        with open(path, "w") as f:
            f.write("\\n".join(f"{k}={v}" for k, v in sorted(data.items())))
'''


def test_no_change_is_no_change():
    files = {"a.py": UTIL, "b.py": "from a import load\n\ndef f():\n    load('x')\n"}
    c = compared(files, files)
    assert not c.nodes and not c.edges


def test_layout_and_comments_are_no_change_of_structure():
    c = compared({"a.py": "def f(a,b):\n    return a+b\n"}, {"a.py": "# new comment\ndef f(\n    a, b,\n):\n    # why\n    return a + b\n"})
    assert what(c) == {}


def test_a_moved_function_keeps_its_identity():
    base = {"a.py": UTIL, "b.py": "from a import load\n\ndef f():\n    load('x')\n", "io.py": ""}
    head = {"a.py": UTIL[UTIL.index("    def save"):], "io.py": UTIL[:UTIL.index("    def save")], "b.py": "from io_ import load\n\ndef f():\n    load('x')\n"}
    head["io_.py"] = head.pop("io.py")
    base["io_.py"] = base.pop("io.py")
    c = compared(base, head)
    assert what(c) == {"io_.py::load": "moved"}
    assert {k: e["status"] for k, e in c.edges.items()} == {("import", "b.py", "a.py"): "removed", ("import", "b.py", "io_.py"): "added"}


def test_a_renamed_function_is_recognised_by_its_code():
    c = compared({"a.py": UTIL}, {"a.py": UTIL.replace("def load", "def read_config")})
    assert what(c) == {"a.py::read_config": "renamed"}


def test_small_functions_are_not_paired_by_chance():
    c = compared({"a.py": "def first():\n    return 1\n"}, {"a.py": "def second():\n    return 2\n"})
    assert what(c) == {"a.py::first": "removed", "a.py::second": "added"}


def test_a_renamed_file_carries_its_contents():
    base = {"old/a.py": UTIL, "b.py": "from old.a import load\n\ndef f():\n    load('x')\n"}
    head = {"new/a.py": UTIL, "b.py": "from new.a import load\n\ndef f():\n    load('x')\n"}
    c = compared(base, head, {"old/a.py": "new/a.py"})
    assert what(c) == {} and c.nodes["new/a.py"]["status"] == "moved" and not c.edges


def test_kinds_of_change():
    base = {"a.py": '''
        class A: ...
        class B: ...

        class C(A):
            def same(self): return 1
            def args(self, x): return 1
            def code(self): return 1
            @property
            def mark(self): return 1
    '''}
    head = {"a.py": '''
        class A: ...
        class B: ...

        class C(B):
            def same(self): return 1
            def args(self, x, y=1): return 1
            def code(self): return 2
            @cached_property
            def mark(self): return 1
    '''}
    c = compared(base, head)
    assert what(c) == {"a.py::C": "bases", "a.py::C.args": "signature", "a.py::C.code": "body", "a.py::C.mark": "marks"}
    assert {k[0] + " " + k[2]: e["status"] for k, e in c.edges.items()} == {"inherit a.py::A": "removed", "inherit a.py::B": "added"}


def test_a_call_whose_target_became_known_is_no_new_call():
    base = {"a.py": "class A:\n    def go(self): ...\n\ndef f(x):\n    x.go()\n"}
    head = {"a.py": "class A:\n    def go(self): ...\n\ndef f(x: A):\n    x.go()\n"}
    c = compared(base, head)
    assert what(c) == {"a.py::f": "signature"} and not c.edges


def test_the_same_input_gives_the_same_document():
    base = {"a.py": UTIL, "b.py": "from a import load\n\ndef f():\n    load('x')\n", "c/d.py": "import b\n"}
    head = {"a.py": UTIL.replace("def load(path)", "def load(path, sep)"), "b.py": "from a import load, save\n\ndef f():\n    save('x', {})\n", "c/e.py": "import b\nb.f()\n"}
    assert json.dumps(diff(base, head)) == json.dumps(diff(dict(reversed(base.items())), dict(reversed(head.items()))))


# -- findings ------------------------------------------------------------------------------------------
def test_calls_that_no_longer_fit():
    base = {"a.py": "def f(a, b=1): ...\n\nclass K:\n    def __init__(self, x): ...\n", "b.py": "from a import f, K\n\ndef g(args):\n    f(1)\n    f(1, 2)\n    f(1, b=3)\n    f(*args)\n    K(1)\n"}
    head = {**base, "a.py": "def f(a, c, *, d=1): ...\n\nclass K:\n    def __init__(self, x, y): ...\n"}
    assert finding(diff(base, head), "broken-call") == ["g → f: 빠진 필수 인자: c", "g → f: 없는 인자: b", "g → K.__init__: 빠진 필수 인자: y"]


def test_imports_and_calls_left_behind():
    base = {"a.py": "def f(): ...\ndef g(): ...\n", "b.py": "import a\nfrom a import f\n\ndef h():\n    f()\n    a.g()\n"}
    head = {**base, "a.py": "x = 1\n"}
    d = diff(base, head)
    assert finding(d, "dangling-import") == ["a.f"]
    assert finding(d, "dangling-call") == ["h → f", "h → g"]


def test_import_cycles_are_reported_once_and_only_when_new():
    knot = {"a.py": "import b\n", "b.py": "import a\n", "c.py": "", "d.py": "import c\n"}
    assert finding(diff({**knot, "b.py": ""}, knot), "cycle") == ["b.py → a.py → b.py"]
    assert finding(diff(knot, {**knot, "e.py": "import a\n", "a.py": "import b, e\n"}), "cycle") == []      # an old knot with one more file
    joined = {**knot, "a.py": "import b, d\n", "c.py": "import b\n"}
    assert len(finding(diff(knot, joined), "cycle")) == 1
    lazy = {**knot, "b.py": "def f():\n    import a\n"}
    assert finding(diff({**knot, "b.py": ""}, lazy), "cycle") == []


def test_public_names_that_moved_away():
    base = {"pkg/a.py": UTIL + "\n    def _inner(): ...\n", "pkg/b.py": ""}
    moved = UTIL[UTIL.index("    def save"):]
    d = diff(base, {"pkg/a.py": UTIL[:UTIL.index("    def save")], "pkg/b.py": moved})
    assert finding(d, "gone-name") == ["save → pkg/b.py"]
    kept = diff(base, {"pkg/a.py": "    from pkg.b import save\n" + UTIL[:UTIL.index("    def save")], "pkg/b.py": moved})
    assert finding(kept, "gone-name") == []                     # still importable from its old place


def test_moving_a_go_file_inside_its_package_changes_nothing_for_others():
    code = "package store\n\nfunc Open() int { return 1 + 2 + 3 }\n"
    base = {"go.mod": "module m\n", "store/a.go": code, "main.go": 'package main\n\nimport "m/store"\n\nfunc main() { store.Open() }\n'}
    head = {"go.mod": "module m\n", "store/b.go": code, "main.go": base["main.go"]}
    d = diff(base, head, {"store/a.go": "store/b.go"})
    assert finding(d, "gone-name") == [] and not [e for e in d["file_edges"] if e["status"] != "same"]


def test_a_new_abstract_method_and_a_stale_override():
    base = {"a.py": "from abc import ABC, abstractmethod\n\nclass Base(ABC):\n    def run(self, x): ...\n\nclass Child(Base):\n    def run(self, x): ...\n"}
    head = {"a.py": "from abc import ABC, abstractmethod\n\nclass Base(ABC):\n    def run(self, x, y): ...\n    @abstractmethod\n    def stop(self): ...\n\nclass Child(Base):\n    def run(self, x): ...\n"}
    d = diff(base, head)
    assert finding(d, "missing-override") == ["Child에 stop 구현이 없음"] and finding(d, "stale-override") == ["Child.run에 y 없음"]


def test_first_use_of_an_outside_package():
    d = diff({"a.py": "import numpy\n"}, {"a.py": "import numpy\nimport torch\n", "tests/test_a.py": "import hypothesis\n"})
    assert finding(d, "new-package") == ["hypothesis (테스트 파일 1개)", "torch (파일 1개)"]


# -- the map -------------------------------------------------------------------------------------------
def test_components_and_the_dependencies_between_them():
    base = {"core/a.py": UTIL, "web/app.py": "def run(): ...\n", "tools/x.py": "from core.a import save\n"}
    head = {"core/a.py": UTIL, "web/app.py": "from core.a import load\n\ndef run():\n    load('x')\n", "jobs/j.py": "from web.app import run\n\nrun()\n"}
    d = diff(base, head)
    assert {c["id"]: c["status"] for c in d["components"]} == {"core": "same", "web": "modified", "jobs": "added", "tools": "removed"}
    assert {(e["source"], e["target"]): (e["status"], e.get("plus"), e.get("minus")) for e in d["component_edges"]} == {("web", "core"): ("added", 2, 0), ("jobs", "web"): ("added", 2, 0), ("tools", "core"): ("removed", 0, 1)}
    assert d["headline"][:3] == ["새 컴포넌트 1개: `jobs`", "없어진 컴포넌트 1개: `tools`", "원래 있던 컴포넌트 사이의 의존 1개 추가 (예: `web` → `core`)"]


def test_tests_beside_the_code_are_kept_apart():
    go = {"go.mod": "module m\n", "a/a.go": "package a\n\nfunc A() {}\n", "b/b.go": "package b\n\nfunc B() {}\n"}
    d = diff(go, {**go, "a/a_test.go": 'package a\n\nimport "m/b"\n\nfunc TestA() { A(); b.B() }\n'})
    assert {c["id"]: c["test"] for c in d["components"] if c["status"] != "same"} == {"a (테스트)": True}
    assert d["headline"] == ["테스트만 바뀌었습니다"] and d["summary"]["code"].get("function") is None


def test_a_declaration_and_its_code_count_once():
    base = {"a.h": "int add(int a);\n", "a.cpp": '#include "a.h"\nint add(int a) { return a; }\n'}
    head = {"a.h": "int add(int a, int b);\n", "a.cpp": '#include "a.h"\nint add(int a, int b) { return a + b; }\n'}
    d = diff(base, head)
    assert d["summary"]["code"]["function"] == {"modified": 1}
    assert [s["id"] for s in d["symbols"] if s["status"] != "same"] == ["a.cpp::add"]


def test_files_that_cannot_be_read_are_listed():
    d = diff({"a.py": "x = 1\n", "b.txt": "one"}, {"a.py": "x = 2\n", "b.txt": "two", "c.py": "\0", "d.py": "#" * 2_100_000, "e.py": "def f(:\n    pass\n"})
    assert {f["path"]: f["why"] for f in d["other_files"]} == {"b.txt": "", "c.py": "텍스트가 아님", "d.py": "2MB가 넘음", "e.py": "읽지 못한 문법이 일부 있음"}
    text = markdown(d)
    assert "구조를 읽지 않는 변경 파일 3개는" in text and "읽지 못한 파일이 1개" in text and "`e.py`" in text


def test_what_counts_as_the_same_code():
    from codemap_diff.facts import normal

    def same(a, b, indented=True):
        return normal(a, indented) == normal(b, indented)

    assert same("\n    x = f(a, b)\n    return x", "\n  x = f(\n      a,\n      b,\n  )\n\n  return x")
    assert same("\n    a = b + \\\n        c", "\n    a = b + c")
    assert not same("\n    if a:\n        b()\n        c()", "\n    if a:\n        b()\n    c()")
    assert same("{\n  if (a) {\n    b();\n  }\n}", "{ if (a) { b(); } }", indented=False)
    assert not same("\n    return 'a  b'", "\n    return 'a b'")
    assert not same("\n    return 1", "\n    return 2")


def test_a_new_docstring_is_no_change_of_code():
    base = {"a.py": "def f(x):\n    if x:\n        g()\n    return 1\n"}
    head = {"a.py": 'def f(x):\n    """What it does."""\n    if x:\n        g()\n    return 1\n'}
    assert what(compared(base, head)) == {}
