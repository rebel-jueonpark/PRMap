"""Forms of code that the languages' own type checkers follow and that were once missed here."""
from conftest import links, read


def test_the_module_around_a_file_is_meant_when_a_copy_has_the_same_name():
    go = {
        "pkg/io.go": "package pkg\n\nfunc Open() {}\n",
        "main.go": "package main\n\nimport \"example.com/tool/pkg\"\n\nfunc main() { pkg.Open() }\n",
    }
    s = read({
        "go.mod": "module example.com/tool\n", **go,
        ".ci/testdata/go.mod": "module example.com/tool\n", **{f".ci/testdata/{p}": text for p, text in go.items()},
        "package.json": '{"workspaces": ["packages/*"]}',
        "packages/ui/package.json": '{"name": "@acme/ui"}', "packages/ui/src/index.ts": "export function mix() {}\n",
        "packages/app/src/a.ts": "import { mix } from '@acme/ui';\nexport function run() { mix(); }\n",
        "test/fixtures/ui/package.json": '{"name": "@acme/ui"}', "test/fixtures/ui/src/index.ts": "export function mix() {}\n",
    })
    assert links(s) == {
        "main.go::main -> pkg/io.go::Open",
        ".ci/testdata/main.go::main -> .ci/testdata/pkg/io.go::Open",
        "packages/app/src/a.ts::run -> packages/ui/src/index.ts::mix",
    }


def test_go_type_arguments_channels_and_names_that_are_also_builtins():
    s = read({"go.mod": "module a\n", "a.go": '''
        package a

        type job struct{}
        type jobs []*job
        type Pool struct { next *Color }
        type Color struct{}

        func (j *job) run() {}
        func (p *Pool) Color() *Color { return p.next }
        func (c *Color) Bold() {}
        func first[T any](x T) T { return x }
        func max(a, b int) int { return a }

        func Work(queue chan *job, all jobs, p *Pool) {
            select {
            case j := <-queue:
                j.run()
            }
            first[string]("x")
            max(1, 2)
            p.Color().Bold()
        }
        func Each(all jobs) {
            for _, j := range all { j.run() }
        }
        func Make() { job := job{}; job.run() }
    '''})
    assert links(s) == {
        "a.go::Work -> a.go::job.run", "a.go::Work -> a.go::first", "a.go::Work -> a.go::max",
        "a.go::Work -> a.go::Pool.Color", "a.go::Work -> a.go::Color.Bold",
        "a.go::Each -> a.go::job.run", "a.go::Make -> a.go::job", "a.go::Make -> a.go::job.run",
    }


def test_python_collections_and_type_hints():
    s = read({
        "box.py": '''
            from enum import Enum

            class Box:
                def draw(self): ...

            class Side(Enum):
                LEFT = 1
                def flip(self): ...

            class Shelf:
                def __iter__(self) -> "Iterator[Box]": ...
                def __getitem__(self, i) -> "Shelf": ...
                def tidy(self): ...
        ''',
        "main.py": '''
            from typing import TYPE_CHECKING, Generic, Sequence, TypeVar

            import box
            from box import Box, Shelf, Side

            def kernel(x): ...

            def launch(grid):
                kernel[grid](1)

            class Pile:
                def __init__(self, boxes: Sequence[Box]):
                    self.boxes = list(reversed(boxes))

                def show(self):
                    for b in self.boxes[1:]:
                        b.draw()

            def pairs(xs: list[Box], ys: list[Side]):
                for x, y in zip(xs, ys):
                    x.draw()
                    y.flip()

            def sides():
                return [s.flip() for s in Side]

            def shelf(s: Shelf):
                for b in s:
                    b.draw()
                s[0].tidy()

            def hint(box: box.Box):
                box.draw()

            if TYPE_CHECKING:
                Base = Shelf
            else:
                Base = Box

            class Crate(Base): ...
        ''',
    })
    assert links(s) == {
        "main.py::launch -> main.py::kernel", "main.py::Pile.show -> box.py::Box.draw",
        "main.py::pairs -> box.py::Box.draw", "main.py::pairs -> box.py::Side.flip", "main.py::sides -> box.py::Side.flip",
        "main.py::shelf -> box.py::Box.draw", "main.py::shelf -> box.py::Shelf.tidy", "main.py::hint -> box.py::Box.draw",
    }
    assert links(s, "inherit") == {"main.py::Crate -> box.py::Box"}


def test_cpp_macros_announced_classes_and_conditions_inside_expressions():
    s = read({
        "env.h": "class Env {\n public:\n  void Open();\n};\n",
        "cache.h": '''
            class Env;
            class Cache {
             public:
              Cache(int n);
              void Clear();
              Cache* Next();
             private:
              Env* const env_;
              Cache* list_ GUARDED_BY(mutex_);
              int n_;
            };
        ''',
        "cache.cc": '''
            #include "cache.h"
            Cache::Cache(int n)
                :
            #if !defined(NDEBUG)
                  env_(0),
            #else
                  env_(1),
            #endif
                  n_(n) {
              list_[n].Clear();
            }
            void Cache::Clear() { env_->Open(); }
            void Cache::Next() { list_->Clear(); }
        ''',
        "tool.c": "int count(int n);\nint main() { return count(1); }\n",
        "count.c": "int count(int n) { return n; }\n",
    })
    assert links(s) == {
        "cache.cc::Cache.Cache -> cache.cc::Cache.Clear", "cache.cc::Cache.Clear -> env.h::Env.Open",
        "cache.cc::Cache.Next -> cache.cc::Cache.Clear", "tool.c::main -> count.c::count",
    }


def test_rust_result_alias():
    s = read({
        "Cargo.toml": '[package]\nname = "a"\n',
        "src/lib.rs": '''
            pub type Result<T> = std::result::Result<T, String>;

            pub struct Client;
            impl Client {
                pub fn connect() -> crate::Result<Client> { Ok(Client) }
                pub fn get(&self) {}
            }
            pub fn run() -> Result<()> {
                let client = Client::connect()?;
                client.get();
                Ok(())
            }
        ''',
    })
    assert links(s) == {"src/lib.rs::run -> src/lib.rs::Client.connect", "src/lib.rs::run -> src/lib.rs::Client.get"}


def test_one_name_for_several_variables():
    s = read({"a.cpp": '''
        struct Json { void dump(); };
        struct Message { void render(); };
        void show(Json * list, Message last) {
            for (int i = 0; i < 2; i++) { auto msg = list[i]; msg.dump(); }
            Message msg = last;
            msg.render();
        }
    '''})
    assert links(s) == {"a.cpp::show -> a.cpp::Json.dump", "a.cpp::show -> a.cpp::Message.render"}
