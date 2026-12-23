from conftest import links, read


def test_calls_follow_imports_reexports_and_types():
    s = read({
        "app/__init__.py": "from .core import Engine\n",
        "app/core.py": '''
            from .util import helper as h
            from . import util

            class Base:
                def stop(self): ...

            class Engine(Base):
                def __init__(self, size: int):
                    self.pool = util.Pool()

                def run(self):
                    h()
                    self.stop()
                    self.pool.take()
        ''',
        "app/util.py": '''
            def helper(): ...

            class Pool:
                def take(self): ...
        ''',
        "main.py": '''
            import app
            from app import Engine

            def start(engine: Engine):
                engine.run()
                app.Engine(1)
        ''',
    })
    assert links(s) == {
        "app/core.py::Engine.__init__ -> app/util.py::Pool",
        "app/core.py::Engine.run -> app/util.py::helper",
        "app/core.py::Engine.run -> app/core.py::Base.stop",
        "app/core.py::Engine.run -> app/util.py::Pool.take",
        "main.py::start -> app/core.py::Engine",
        "main.py::start -> app/core.py::Engine.run",
    }
    assert links(s, "inherit") == {"app/core.py::Engine -> app/core.py::Base"}
    assert s.edges[("call", "main.py::start", "app/core.py::Engine.run")]["confidence"] == "inferred"
    assert s.edges[("call", "app/core.py::Engine.run", "app/util.py::helper")]["confidence"] == "exact"


def test_a_shared_name_alone_is_no_link():
    s = read({
        "a.py": "def close(): ...\n\nclass File:\n    def close(self): ...\n",
        "b.py": "def f(thing):\n    thing.close()\n    close()\n",
    })
    assert links(s) == set()
    assert s.unresolved["b.py::f"] == {"close"}


def test_imports_for_types_only_and_inside_functions_are_marked():
    s = read({
        "a.py": '''
            from typing import TYPE_CHECKING
            if TYPE_CHECKING:
                from b import B

            def f():
                import c
        ''',
        "b.py": "class B: ...\n",
        "c.py": "",
    })
    assert s.edges[("import", "a.py", "b.py")]["typing"] and s.edges[("import", "a.py", "c.py")]["lazy"]


def test_imports_that_lead_nowhere_and_outside_packages():
    s = read({
        "pkg/__init__.py": "",
        "pkg/a.py": "from pkg.gone import x\nfrom .b import missing, there\nimport numpy as np\nimport os\n",
        "pkg/b.py": "there = 1\n",
    })
    assert [(m["module"], m["name"]) for m in s.missing] == [("pkg.gone", "x"), (".b", "missing")]
    assert set(s.externals) == {"numpy"}


def test_one_name_defined_twice_is_one_node_with_both_signatures():
    s = read({"a.py": '''
        import sys
        if sys.platform == "win32":
            def f(a): ...
        else:
            def f(a, b): ...
    '''})
    assert s.nodes["a.py::f"]["variants"] == ["def f(a)", "def f(a, b)"]


def test_doc_is_the_first_paragraph_on_one_line():
    s = read({"a.py": '''
        def f():
            """Takes the first
            of them.

            More about it.
            """

        def g(name):
            """Returns the one that is registered as
            :attr:`name`, see
            :py:func:`f`.

            :param name: what to look for
            """

        def h(name):
            """
            Looks it up.
            :param name: what to look for
            """
    '''})
    assert [s.nodes[f"a.py::{name}"]["doc"] for name in "fgh"] == [
        "Takes the first of them.", "Returns the one that is registered as :attr:`name`, see :py:func:`f`.", "Looks it up."]


def test_broken_files_are_read_as_far_as_possible():
    s = read({"a.py": "def f():\n    g()\n\ndef g(: ...\n\ndef h():\n    f()\n", "b.py": "\0\0"})
    assert "a.py::h -> a.py::f" in links(s)
    assert s.facts["a.py"].error and s.skipped == {"b.py": "binary"}
