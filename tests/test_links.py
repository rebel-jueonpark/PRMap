"""Forms of code that the languages' own type checkers follow and that were once missed here."""
from conftest import links, read

from codemap_diff.link import Linker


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


def test_rust_macros_come_from_a_use_the_same_package_or_an_export():
    s = read({
        "Cargo.toml": '[workspace]\nmembers = ["glob", "tool", "log2"]\n',
        "glob/Cargo.toml": '[package]\nname = "glob"\n[dependencies]\nlog = "0.4"\n',
        "glob/src/lib.rs": '''
            macro_rules! debug { ($($t:tt)*) => {}; }
            pub mod walk;
            pub fn build() { debug!("x"); }
        ''',
        "glob/src/walk.rs": '''
            pub fn step(n: usize) { debug!("{}", crate::walk::next(n)); log::debug!("not ours"); }
            pub fn next(n: usize) -> usize { n }
        ''',
        "log2/Cargo.toml": '[package]\nname = "log2"\n',
        "log2/src/lib.rs": '''
            #[macro_export]
            macro_rules! note { ($($t:tt)*) => {}; }
            macro_rules! inner { () => {}; }
        ''',
        "tool/Cargo.toml": '[package]\nname = "tool"\n[dependencies]\nglob = { path = "../glob" }\nlog2 = { path = "../log2" }\nlog = "0.4"\n',
        "tool/src/main.rs": '''
            use log::debug;
            use log2::note;

            fn main() {
                debug!("the one of log");
                note!("{}", vec![size(self::helper(2))].len());
                log2::note!("again");
                inner!();
            }
            fn size(n: usize) -> usize { n }
            fn helper(n: usize) -> usize { gone::x!(crate::nothing::here); n }
        ''',
    })
    lib, main = "glob/src/lib.rs", "tool/src/main.rs"
    assert links(s) == {
        f"{lib}::build -> {lib}::debug!", f"glob/src/walk.rs::step -> {lib}::debug!", "glob/src/walk.rs::step -> glob/src/walk.rs::next",
        f"{main}::main -> log2/src/lib.rs::note!", f"{main}::main -> {main}::size", f"{main}::main -> {main}::helper",
    }
    assert not s.missing                                                         # what a macro is given may be anything


def test_java_copies_of_a_package():
    files = {"base/Text.java": "package a.base;\npublic class Text { public static int size() { return 1; } }\n",
             "use/User.java": "package a.use;\nimport a.base.*;\npublic class User { int go() { return Text.size() + a.base.Text.size(); } }\n"}
    s = read({f"{root}/src/a/{p}": text for root in ("android", "jre") for p, text in files.items()})
    assert links(s) == {f"{root}/src/a/use/User.java::User.go -> {root}/src/a/base/Text.java::Text.size" for root in ("android", "jre")}


def test_functions_that_one_c_file_keeps_to_itself():
    dict_c = '''
        #include "dict.h"
        static int hash(int n) { return n; }
        static int dictFind(int n) { return hash(n); }
    '''
    s = read({
        "src/dict.h": "int dictFind(int n);\nint dictSize(void);\n",
        "src/dict.c": '#include "dict.h"\nint dictFind(int n) { return n; }\nint dictSize(void) { return 0; }\n',
        "src/server.c": '#include "dict.h"\nint main(void) { return dictFind(1) + dictSize(); }\n',
        "deps/client/dict.h": "static int dictFind(int n);\n",
        "deps/client/dict.c": dict_c,
        "deps/client/async.c": '#include "dict.c"\nint later(void) { return dictFind(2) + hash(3); }\n',
        "a.cc": '#include "util.h"\nnamespace { int twice(int n) { return n; } }\nint a() { return twice(1); }\n',
        "b.cc": '#include "util.h"\nint b() { return twice(1); }\n',
        "util.h": "int twice(int n);\n",
        "util.cc": '#include "util.h"\nint twice(int n) { return 2 * n; }\n',
    })
    client = "deps/client/dict.c"
    assert links(s) == {
        "src/server.c::main -> src/dict.c::dictFind", "src/server.c::main -> src/dict.c::dictSize", f"{client}::dictFind -> {client}::hash",
        f"deps/client/async.c::later -> {client}::dictFind", f"deps/client/async.c::later -> {client}::hash",
        "a.cc::a -> a.cc::twice", "b.cc::b -> util.cc::twice",
    }
    assert {i: n["definition"] for i, n in s.nodes.items() if "definition" in n} == {
        "src/dict.h::dictFind": "src/dict.c::dictFind", "src/dict.h::dictSize": "src/dict.c::dictSize",
        "deps/client/dict.h::dictFind": f"{client}::dictFind", "util.h::twice": "util.cc::twice",
    }


def includes(files, path):
    return {x.split(" -> ")[1] for x in links(read(files), "import") if x.startswith(path + " -> ")}


def test_an_include_means_the_header_that_the_compiler_would_find():
    files = {
        # common/ is searched, as only it can answer "sampling.h"
        "common/common.h": "", "common/sampling.h": "", "common/log.h": "",
        "tests/backend/common.h": "", "tests/backend/main.cpp": '#include "common.h"\n',
        "tests/chat.cpp": '#include "common.h"\n#include "sampling.h"\n',
        "tools/run/run.cpp": '#include "common.h"\n#include "log.h"\n#include "sampling.h"\n',
        # a library that came along keeps to its own files
        "vendor/zip/include/log.h": "", "vendor/zip/include/zip.h": "", "vendor/zip/zip.c": '#include <zip.h>\n#include "log.h"\n#include <config.h>\n',
        "src/config.h": "", "src/tool.c": '#include "config.h"\n#include <stdio.h>\n',
        # beside a file is where "x.h" looks, not <x.h>
        "io/poll.h": "", "io/poll.c": '#include "poll.h"\n', "io/other.c": "#include <poll.h>\n",
    }
    assert includes(files, "tests/chat.cpp") == {"common/common.h", "common/sampling.h"}
    assert includes(files, "tests/backend/main.cpp") == {"tests/backend/common.h"}
    assert includes(files, "tools/run/run.cpp") == {"common/common.h", "common/sampling.h", "common/log.h"}
    assert includes(files, "vendor/zip/zip.c") == {"vendor/zip/include/zip.h", "vendor/zip/include/log.h"}
    assert includes(files, "src/tool.c") == {"src/config.h"}
    assert includes(files, "io/poll.c") == {"io/poll.h"} and includes(files, "io/other.c") == set()


def test_a_type_that_is_only_announced_does_not_need_its_file():
    files = {
        "api.h": "typedef struct model_s model_t;\nmodel_t *load(void);\nint size(model_t *m);\n",
        "model.c": '#include "api.h"\nstruct model_s { int n; };\nstatic struct model_s one;\nmodel_t *load(void) { return &one; }\nint size(model_t *m) { return m->n; }\n',
        "main.c": '#include "api.h"\nint main(void) { return size(load()); }\n',
        "shape.h": "struct shape_s { int n; };\n", "alias.h": '#include "shape.h"\ntypedef struct shape_s shape_t;\n',
    }
    s = read(files)
    assert links(s, "inherit") == {"alias.h::shape_t -> shape.h::shape_s"}
    assert links(s) == {"main.c::main -> model.c::load", "main.c::main -> model.c::size"}


def test_namespaces_survive_an_if_that_breaks_the_syntax():
    s = read({
        "net.h": "namespace net {\nint open(int n);\nnamespace tls { int start(); }\n}\n",
        "net.cpp": '''
            #include "net.h"
            namespace net {
            #if defined(WIN)
            namespace detail { int step(int n) { return n - 1; } }
            #else
            namespace detail { int step(int n) { return n; } }
            #endif
            int open(int n) {
            #ifdef FAST
              if (n > 1) {
            #else
              if (n > 2) {
            #endif
                return detail::step(n);
              }
              return tls::start();
            }
            namespace tls { int start() { const char* open = "}{"; return '{' + 1; } }  // }
            }
            int outside() { return net::open(1); }
        ''',
    })
    assert s.nodes["net.h::open"]["definition"] == "net.cpp::open" and s.nodes["net.h::start"]["definition"] == "net.cpp::start"
    assert "net.cpp::outside -> net.cpp::open" in links(s)


def test_cpp_macros_that_stand_where_the_grammar_expects_none():
    s = read({
        "k.cu": '''
            #define CHECK_IT(x) use(x)
            int use(int n);
            int limit(int n) { return n; }
            template<int A, int B>
            __launch_bounds__(limit(A), limit(B))
            static __global__ void attention(float* x) { }

            class Pool {
             public:
              Pool(int n) noexcept LOCKS_EXCLUDED(mu) : n_(n) { }
              int size() const EXCLUSIVE_LOCKS_REQUIRED(mu) { return n_; }
              int n_;
            };
            int run(int n) {
              if (n > 1) CHECK_IT(n);
              return (int) CHECK_IT(n);
            }
            // tidy up (as before)
            TEST_CASE("one (or two)",
                      "[pool][size]") {
              Pool pool(1);
              pool.size();
            }
        ''',
    })
    assert {n["name"] for n in s.nodes.values() if n["kind"] == "function"} == {
        "CHECK_IT", "use", "limit", "attention", "run", 'TEST_CASE("one (or two)", "[pool][size]")'}
    assert "k.cu::run -> k.cu::CHECK_IT" in links(s) and 'k.cu::TEST_CASE("one (or two)", "[pool][size]") -> k.cu::Pool.size' in links(s)


def test_cpp_a_function_may_be_called_like_a_type():
    s = read({
        "device.h": """
            enum device_type { DEVICE_CPU, DEVICE_NPU };
            enum device_type device_type(int device);
            struct stat { int size; };
            int stat(const char *path, struct stat *out);
        """,
        "device.cpp": """
            #include "device.h"
            enum device_type device_type(int device) { return DEVICE_NPU; }
            int stat(const char *path, struct stat *out) { return 0; }
        """,
        "main.cpp": """
            #include "device.h"
            struct Watch : stat { int n; };
            int main() {
              struct stat found;
              auto *copy = new struct stat();
              stat("a", &found);
              return device_type(1);
            }
        """,
    })
    assert links(s) == {"main.cpp::main -> device.cpp::stat", "main.cpp::main -> device.cpp::device_type", "main.cpp::main -> device.h::stat"}
    assert links(s, "inherit") == {"main.cpp::Watch -> device.h::stat"}


def test_cpp_smart_pointers_and_templates():
    s = read({
        "own.h": """
            #include <memory>
            namespace own {
            template <class T, bool SAFE = true>
            class Owner : public std::unique_ptr<T> {
             public:
              T *operator->() const { return std::unique_ptr<T>::get(); }
              void Check() const;
              void Swap();
            };
            template <class T> struct Kept { typedef Owner<T> type_t; };
            template <class T, class... ARGS> typename Kept<T>::type_t make_owner(ARGS &&...args);
            template <class T> class Row {
             public:
              T &operator[](int n);
              T &First();
              int Count();
            };
            template <class T> using Many = std::vector<Owner<T>>;
            }
        """,
        "tree.h": """
            #include "own.h"
            namespace own {
            struct Leaf {
              using Ptr = std::shared_ptr<Leaf>;
              void Grow();
              void Check();
            };
            struct Tree {
              Owner<Leaf> leaf;
              std::shared_ptr<Leaf> shared;
              Row<Owner<Leaf>> row;
              std::unordered_map<int, Owner<Leaf>> by_id;
              template <class T> T &Cast();
            };
            }
        """,
        "ways.cpp": """
            #include "tree.h"
            using namespace own;
            void own_pointer(Tree &t) { t.leaf->Grow(); }
            void own_method(Tree &t) { t.leaf.Check(); }
            void std_pointer(Tree &t) { t.shared->Grow(); }
            void std_method(Tree &t) { t.shared.reset(); t.leaf.release(); }
            void dereferenced(Tree &t) { (*t.shared).Grow(); }
            void taken_out(Tree &t) { t.shared.get()->Grow(); }
            void subscript(Tree &t) { t.row[0]->Grow(); }
            void returned(Tree &t) { t.row.First()->Grow(); t.row.Count(); }
            void at_a_key(Tree &t) { t.by_id[1]->Grow(); }
            void pairs(Tree &t) { for (auto &entry : t.by_id) entry.second->Grow(); }
            void bound(Tree &t) { for (auto &[id, leaf] : t.by_id) leaf->Grow(); }
            void found(Tree &t) { auto it = t.by_id.find(1); it->second->Grow(); }
            void given(Tree &t) { t.Cast<Leaf>().Grow(); }
            void made() { auto leaf = make_owner<Leaf>(1); leaf->Grow(); }
            void made_by_std() { auto leaf = std::make_shared<Leaf>(); leaf->Grow(); }
            void named(Leaf::Ptr leaf) { leaf->Grow(); }
            void short_name(Many<Leaf> &many) { many[0]->Grow(); }
            void to_a_pointer(Owner<Leaf> *slot) { slot->Swap(); (*slot)->Grow(); }
            void from_elsewhere(scoped_refptr<Leaf> leaf, std::stack<Leaf *> stack) { leaf->Grow(); stack.top()->Grow(); }
            void no_pointer(flat_map<Leaf, int> *map) { map->Check(); std::vector<Leaf>(3).Check(); }
            void several(Tree &t) {
              if (t.leaf) { auto x = make_owner<Leaf>(1); x->Grow(); }
              else { Tree x; x.Cast<Leaf>(); }
            }
        """,
    })
    ways = {link.split(" -> ")[0].split("::")[1]: set() for link in links(s)}
    for link in links(s):
        ways[link.split(" -> ")[0].split("::")[1]].add(link.split("::")[-1])
    grow = {"Leaf.Grow"}
    assert ways == {
        "own_pointer": grow, "own_method": {"Owner.Check"}, "std_pointer": grow, "dereferenced": grow, "taken_out": grow,
        "subscript": grow, "returned": {"Row.First", "Row.Count", "Leaf.Grow"}, "at_a_key": grow, "pairs": grow, "bound": grow, "found": grow,
        "given": {"Tree.Cast", "Leaf.Grow"}, "made": {"make_owner", "Leaf.Grow"}, "made_by_std": {"Leaf", "Leaf.Grow"}, "named": grow,
        "short_name": grow, "to_a_pointer": {"Owner.Swap", "Leaf.Grow"}, "from_elsewhere": grow, "several": {"make_owner", "Leaf.Grow", "Tree", "Tree.Cast"},
    }


def test_cpp_methods_with_one_name():
    s = read({
        "db.h": """
            struct Result { void Print(); };
            struct Stream { void Print(); };
            class Db {
             public:
              Result Query(const char *sql);
              template <class... ARGS> Stream Query(const char *sql, ARGS... args) { return Stream(); }
              Result Join() { return Join(1); }
              Result Join(int n);
              template <class T> T Get();
            };
            template <class T> T Db::Get() { return T(); }
        """,
        "db.cpp": """
            #include "db.h"
            Result Db::Query(const char *sql) { return Result(); }
            Result Db::Join(int n) { return Result(); }
            void run(Db &db) { db.Query("a").Print(); db.Join(); db.Get<Stream>().Print(); }
        """,
    })
    assert {link for link in links(s) if link.startswith("db.cpp::run")} == {
        "db.cpp::run -> db.cpp::Db.Query", "db.cpp::run -> db.h::Result.Print", "db.cpp::run -> db.cpp::Db.Join",
        "db.cpp::run -> db.h::Db.Get", "db.cpp::run -> db.h::Stream.Print",
    }


def test_names_that_lead_back_to_themselves():
    s = read({
        "app.ts": """
            declare var angular: angular.IAngularStatic;
            export const app = angular.module("app", []);
        """,
        "go.mod": "module a\n",
        "suite.go": """
            package a

            var _ = register(func() {
                type size struct{ n int }
                grow := func(size size) { use(size.n) }
                grow(size{1})
            })

            func register(f func()) bool { return true }
            func use(n int) {}
        """,
        "one.py": "import two\nlimit = two.limit\nlimit.check()\n",
        "two.py": "import one\nlimit = one.limit\n",
        "box.py": """
            class Box:
                @property
                def side(self) -> box.side: ...
            box = Box()
            box.side.draw()
        """,
        "Cargo.toml": '[package]\nname = "a"\n',
        "src/lib.rs": "mod get;\nmod put;\npub fn get() { get::one(); }\npub fn put() {}\n",
        "src/get.rs": "use crate::put::*;\npub fn one() { two(); }\n",
        "src/put.rs": "use crate::get::*;\npub fn two() { gone(); }\n",
        "data/old.rs": "use super::*;\nfn step() { next(); }\nfn next() {}\n",
        "tree.cc": """
            template <class T> auto total(const T &x) -> decltype(total(x.left));
            std::shared_ptr<decltype(root->get())> root;
            std::pair<decltype(ends.first), int> ends;
            void show(int n) { total(n).print(); root->print(); ends.first.print(); }
        """,
    })
    assert links(s) == {
        "suite.go -> suite.go::register", "suite.go -> suite.go::use", "box.py -> box.py::Box", "src/lib.rs::get -> src/get.rs::one",
        "src/get.rs::one -> src/put.rs::two", "data/old.rs::step -> data/old.rs::next", "tree.cc -> tree.cc::total", "tree.cc::show -> tree.cc::total",
    }


def test_cpp_each_arrow_of_a_long_chain_is_followed_once(monkeypatch):
    steps, value = [], Linker.value
    monkeypatch.setattr(Linker, "value", lambda self, *place: steps.append(place) or value(self, *place))
    read({"copy_test.cc": f"BENCHMARK(copy){'->Arg(8)' * 16};"})
    assert len(steps) < 1000                                                     # 655,271 when every -> doubled them
