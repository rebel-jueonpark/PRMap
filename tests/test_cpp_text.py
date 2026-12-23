"""C and C++ whose text the grammar cannot take as it stands: macros and conditions that cut through the syntax."""
from conftest import links, read


def places(s, path):
    """name -> (first line, last line) of everything that is defined in a file"""
    return {n["name"]: (n["line"], n["end_line"]) for n in s.nodes.values() if n["path"] == path and n["kind"] != "file"}


def test_macros_beside_a_declaration():
    s = read({
        "pool.h": '''
            #define ALIGNED __attribute__((aligned(64)))
            struct ALIGNED barrier { int n; };
            #define HOT __attribute__((hot))
            struct plain { int n; };

            struct flags {
              BIT(open);
              BIT(done);
              int n;
            };
            struct handle {
              HANDLE_FIELDS
              /* and more */
              PRIVATE_FIELDS
              int fd;
            };
            class Catalog {
             public:
              Catalog(int);
              CORE_API Pointer<Entry>
              CreateTable(int n);
              [[deprecated("use the other (one)")]] CORE_API
                  Pointer<Entry>
                  GetEntry(int n);
             FOR_TESTS_ONLY:
              void Reset();
            };
            CORE_EXPORT void CORE_NOTHROW
            release(int n);
        ''',
        "fill.c": '''
            void fill(void) {
              Color c = LITERAL(Color){ 1, 2 };
              draw(1, LITERAL(Color){ 3, 4 });
            }
            void after(void) { fill(); }
        ''',
        "guard.cpp": '''
            int start_all(int n) {
              LIB_TRY {
                return n;
              }
              LIB_CATCH (const Error& e) {
                return -1;
              }
            }
            int start_one(int n) {
              LIB_TRY {
                return n;
              } LIB_CATCH_ALL {
                return -1;
              }
            }
        ''',
        "base.cpp": '''
            struct Base { Base(int n) {} };
            struct Derived : Base { Derived(int n); int size() { return 1; } };
            Derived::Derived(int n) : BASE(n) {
              size();
            }
        ''',
    })
    assert places(s, "pool.h") == {
        "barrier": (2, 2), "plain": (4, 4), "flags": (6, 10), "handle": (11, 16), "Catalog": (19, 19),
        "CreateTable": (20, 21), "GetEntry": (24, 24), "Reset": (26, 26), "release": (28, 29),
    }
    assert places(s, "fill.c") == {"fill": (1, 4), "after": (5, 5)}
    assert places(s, "guard.cpp") == {"start_all": (1, 8), "start_one": (9, 15)}
    assert links(s) == {"fill.c::after -> fill.c::fill", "base.cpp::Derived.Derived -> base.cpp::Derived.size"}


def test_conditions_that_cut_through_a_statement():
    s = read({
        "poll.c": '''
            int poll_one(int fd) { return fd; }
            int poll_two(int fd) { return fd; }
            int gone(int fd) { return fd; }

            #if 0
            int dead(void) { return gone(1); }
            #endif

            int wait_for(int fd) {
            #ifdef USE_ONE
              if (poll_one(fd))
            #else
              if (poll_two(fd))
            #endif
              {
                return 1;
              }
              if (fd > 2) {
                return 2;
            #ifdef USE_ONE
              } else if (fd > 1) {
                return poll_one(fd);
            #endif
              } else {
                return 0;
              }
            #ifdef USE_TWO
              if (fd) { return 3; }
            #endif
              else { return poll_two(1); }
              return (fd
            #ifdef USE_TWO
                  || poll_two(fd)
            #endif
              );
            }

            int
            #ifdef USE_ONE
            start(int fd, int n)
            #else
            start(int fd)
            #endif
            { return wait_for(fd); }
        ''',
        "api.h": '''
            #ifdef __cplusplus
            extern "C" {
            #endif
            int start_all(void);
            #ifdef __cplusplus
            }
            #endif
        ''',
        "large.c": "#ifndef HAVE_THREADS\nint create(void) NOT_REACHED\n#else\n" + "".join(f"int step_{n}(void) {{ return {n}; }}  /* one of many steps */\n" for n in range(120)) + "#endif\n",
    })
    assert places(s, "poll.c") == {"poll_one": (1, 1), "poll_two": (2, 2), "gone": (3, 3), "wait_for": (9, 36), "start": (38, 44)}
    assert links(s) == {"poll.c::wait_for -> poll.c::poll_one", "poll.c::wait_for -> poll.c::poll_two", "poll.c::start -> poll.c::wait_for"}
    assert places(s, "api.h") == {"start_all": (4, 4)}
    assert len([name for name in places(s, "large.c") if name.startswith("step_")]) == 120


def test_a_function_does_not_take_in_the_code_after_it():
    after = """
        int next_one(int n) { return n; }
        int last_one(int n) { return next_one(n); }
    """
    s = read({
        "types.cpp": """
            #define ROUND_TRIP(kind, type, value, text) check<type>(value, text)
            void trip() {
              ROUND_TRIP(date, int32_t, 19797, "2024-03-15");
              ROUND_TRIP(time, const char *, 3 * 1000, "12:34:56");
              next_one(1);
            }
        """ + after,
        "else.cpp": """
            template <int N>
            int pick(int n) {
              CONSTEXPR_IF (N == 1) {
                return next_one(n);
              }
              else {
                return n;
              }
            }
        """ + after,
        "asm.c": """
            void spin(int n) {
              next_one(n);
              __asm__ volatile(
                  "vsetvli t0, x0 \\n"
                  INSTR(vmadotsu) "v20, v2, i8 \\n"
                  "addi t0, t0 }"
                  : [N] "+r"(n) : : "cc");
            }
        """ + after,
        "same.c": """
            void same(void) { next_one(1); }
        """ + after,
    })
    for path, first in (("types.cpp", {"trip", "ROUND_TRIP"}), ("else.cpp", {"pick"}), ("asm.c", {"spin"}), ("same.c", {"same"})):
        assert set(places(s, path)) == {*first, "next_one", "last_one"}, path
        assert f"{path}::last_one -> {path}::next_one" in links(s)
    assert {"types.cpp::trip -> types.cpp::ROUND_TRIP", "types.cpp::trip -> types.cpp::next_one", "else.cpp::pick -> else.cpp::next_one",
            "asm.c::spin -> asm.c::next_one"} <= links(s)


def test_macros_around_a_declaration_or_its_parameters():
    s = read({
        "lib.h": '''
            #define LIST \\
                ITEM(1) /* one */ \\
                ITEM(2)
            #define lib_inline static inline
            LIB_DEPRECATED(LIB_API struct batch batch_one(
                    int32_t * tokens,
                    int32_t   n),
                "use the other, (longer) one");
            LIB_API void after(int n);
            int close_all OF((struct batch *b));
            void update(state_t* LIB_RESTRICT const state, const char* restrict input);
            void LIB_NOTHROW *lib_malloc(size_t n);
            void names(STACK_OF(NAME) *names, int n);
            int __cdecl legacy(int n);
            lib_inline int small(int n) { return n; }
            enum kinds {
            #define X(name) KIND_##name,
              KIND_MAP(X)
            #undef X
              KIND_LAST
            };
            union any { KIND_MAP(FIELD) };
            void last(int n);
        ''',
        "use.c": '''
            #include "lib.h"
            void use(void) {
              CHECK(small(1), "x");
              LOG_IF(not_yet, small(2));
              batch_one(0, 1);
            }
        ''',
    })
    found = places(s, "lib.h")
    assert set(found) == {"batch_one", "after", "close_all", "update", "lib_malloc", "names", "legacy", "small", "kinds", "any", "last"}
    assert found["batch_one"] == (5, 8) and found["last"] == (23, 23)
    assert links(s) == {"use.c::use -> lib.h::small", "use.c::use -> lib.h::batch_one"}


def test_a_function_is_not_lost():
    after = """
        int next_one(int n) { return n; }
        int last_one(int n) { return next_one(n); }
    """
    s = read({
        "args.c": """
            void pack(int n) {
              write_all(n,
            #ifdef BIG_ENDIAN
                      swap(n), 1);
            #else
                      n, 2);
            #endif
            }
        """ + after,
        "loop.c": """
            #define VECTOR(name, from, to) name
            static void negate(int n, float * d, const float * s) {
              UNARY_LOOP(n,
                vle32.v v0, (s) ;
                { vfneg.v v1, v0 }
              , d);
              next_one(n);
            }
        """ + after,
    })
    assert set(places(s, "args.c")) == {"pack", "next_one", "last_one"}
    assert set(places(s, "loop.c")) == {"negate", "VECTOR", "next_one", "last_one"}
    assert {"args.c::last_one -> args.c::next_one", "loop.c::last_one -> loop.c::next_one"} <= links(s)


def test_a_struct_of_the_system_is_not_the_one_of_the_same_name_elsewhere():
    s = read({
        "port.h": "struct timeval { long sec; };\n", "port.c": '#include "port.h"\nlong now(void) { struct timeval t; return t.sec; }\n',
        "queue.h": "struct queue *queue_new(void);\n", "queue.c": '#include "queue.h"\nstruct queue { int n; };\n',
        "example.c": """
            #include <sys/time.h>
            #include "queue.h"
            void wait(void) { struct timeval t; struct queue *q = queue_new(); }
        """,
    })
    assert links(s) == {"port.c::now -> port.h::timeval", "example.c::wait -> queue.h::queue_new"}


def test_the_nearest_namespace_is_meant_also_when_a_macro_names_it():
    s = read({
        "other/detail.h": "namespace detail { int step(int n); }\n",
        "web.h": '''
            #define WEB_NAMESPACE web
            namespace WEB_NAMESPACE {
            namespace detail { inline int step(int n) { return n; } }
            inline int fetch(int n) { return detail::step(n); }
            }
        ''',
        "main.cpp": '#include "web.h"\nusing namespace web;\nint main() { return fetch(1); }\n',
        "second.cpp": '#include "web.h"\nint second() { return web::detail::step(1); }\n',
    })
    assert links(s) == {"web.h::fetch -> web.h::step", "main.cpp::main -> web.h::fetch", "second.cpp::second -> web.h::step"}
