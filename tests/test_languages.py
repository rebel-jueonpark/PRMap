"""One small project per language, with every link that should be found and none that should not."""
from conftest import links, read

from codemap_diff import lang


def test_typescript():
    s = read({
        "package.json": '{"name": "root", "workspaces": ["packages/*"]}',
        "tsconfig.json": '{"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["app/*"]}, /* a comment */ }}',
        "packages/ui/package.json": '{"name": "@acme/ui", "exports": {".": "./dist/index.js", "./parts/*": {"types": "./dist/types/ui/parts/*.d.ts"}}}',
        "packages/ui/src/index.ts": "export { Button as Knob } from '../parts/button';\nexport * from './color';\n",
        "packages/ui/src/color.ts": "export const mix = (a: string) => a;\n",
        "packages/ui/parts/button.tsx": "export function Button() { return <b/>; }\n",
        "app/store.ts": '''
            export interface Store { save(): void }
            export class Memory implements Store {
              save() {}
              static open(): Memory { return new Memory(); }
            }
            export default function make() { return Memory.open(); }
        ''',
        "app/main.tsx": '''
            import make, { Memory } from '@/store';
            import type { Store } from './store';
            import { Knob, mix } from '@acme/ui';
            import { Button } from '@acme/ui/parts/button';
            import React from 'react';

            function use(store: Store) { store.save(); }

            export const App = () => {
              const m = Memory.open();
              m.save();
              make();
              mix('red');
              return <Knob><Button/></Knob>;
            };
        ''',
    })
    assert links(s) == {
        "app/store.ts::Memory.open -> app/store.ts::Memory",
        "app/store.ts::make -> app/store.ts::Memory.open",
        "app/main.tsx::use -> app/store.ts::Store.save",
        "app/main.tsx::App -> app/store.ts::Memory.open",
        "app/main.tsx::App -> app/store.ts::Memory.save",
        "app/main.tsx::App -> app/store.ts::make",
        "app/main.tsx::App -> packages/ui/src/color.ts::mix",
        "app/main.tsx::App -> packages/ui/parts/button.tsx::Button",
    }
    assert links(s, "inherit") == {"app/store.ts::Memory -> app/store.ts::Store"}
    assert set(s.externals) == {"react"} and not s.missing
    assert s.nodes["app/store.ts::Store"]["form"] == "interface" and s.nodes["app/main.tsx"]["lang"] == "typescript"


def test_javascript_modules():
    s = read({
        "lib/index.js": "exports.run = function run() { return helper(); };\nfunction helper() {}\n",
        "index.js": "module.exports = require('./lib');\n",
        "bin/cli.js": "const { run } = require('..');\nconst lib = require('../lib');\nfunction main() { run(); lib.run(); lib.gone(); }\n",
    })
    assert links(s) == {"lib/index.js::run -> lib/index.js::helper", "bin/cli.js::main -> lib/index.js::run"}
    assert s.nodes["index.js"]["lang"] == "javascript"


def test_go():
    s = read({
        "go.mod": "module example.com/shop\n\ngo 1.22\n",
        "main.go": '''
            package main

            import (
                "fmt"
                db "example.com/shop/internal/store"
                "github.com/pkg/errors"
            )

            func main() {
                s := db.Open()
                s.Save(1)
                fmt.Println(errors.New("x"))
                total(2)
            }
        ''',
        "total.go": "package main\n\nfunc total(n int) int { return n }\n",
        "internal/store/store.go": '''
            package store

            type Saver interface { Save(id int) error }
            type base struct{}
            type Store struct { base; next *Store }

            func Open() *Store { return &Store{} }
            func (b *base) Close() {}
        ''',
        "internal/store/save.go": '''
            package store

            func (s *Store) Save(id int) error { s.Close(); return s.next.Save(id - 1) }
        ''',
    })
    assert links(s) == {
        "main.go::main -> internal/store/store.go::Open",
        "main.go::main -> internal/store/save.go::Store.Save",
        "main.go::main -> total.go::total",
        "internal/store/store.go::Open -> internal/store/store.go::Store",
        "internal/store/save.go::Store.Save -> internal/store/store.go::base.Close",
    }
    assert links(s, "inherit") == {"internal/store/store.go::Store -> internal/store/store.go::base"}
    assert "main.go -> internal/store/store.go" in links(s, "import")
    assert set(s.externals) == {"github.com/pkg/errors"} and not s.missing


def test_java():
    s = read({
        "src/main/java/com/acme/Shape.java": '''
            package com.acme;

            public abstract class Shape {
                public abstract double area();
                public double twice() { return 2 * area(); }
            }
        ''',
        "src/main/java/com/acme/round/Circle.java": '''
            package com.acme.round;

            import com.acme.Shape;
            import com.acme.Gone;
            import java.util.List;

            public class Circle extends Shape {
                private final Circle inner;
                public Circle(Circle inner) { this.inner = inner; }
                @Override public double area() { return inner.twice() + Scale.of(2).by(3); }
                static class Scale {
                    static Scale of(int n) { return new Scale(); }
                    double by(int n) { return n; }
                }
            }
        ''',
    })
    circle, shape = "src/main/java/com/acme/round/Circle.java::Circle", "src/main/java/com/acme/Shape.java::Shape"
    assert links(s) == {
        f"{shape}.twice -> {shape}.area", f"{circle}.area -> {shape}.twice",
        f"{circle}.area -> {circle}.Scale.of", f"{circle}.area -> {circle}.Scale.by", f"{circle}.Scale.of -> {circle}.Scale",
    }
    assert links(s, "inherit") == {f"{circle} -> {shape}"}
    assert [m["text"] for m in s.missing] == ["com.acme.Gone"]


def test_rust():
    s = read({
        "Cargo.toml": '[workspace]\nmembers = ["core", "cli"]\n',
        "core/Cargo.toml": '[package]\nname = "my-core"\nversion = "0.1.0"\n',
        "core/src/lib.rs": "pub mod engine;\npub use engine::Engine;\n",
        "core/src/engine.rs": '''
            use crate::engine::parts::Wheel;
            pub mod parts;

            pub trait Drive { fn go(&self); fn twice(&self) { self.go(); self.go(); } }

            pub struct Engine { wheel: Wheel }

            impl Engine {
                pub fn new() -> Self { Engine { wheel: Wheel::default() } }
            }

            impl Drive for Engine {
                fn go(&self) { self.wheel.turn(); }
            }

            #[cfg(test)]
            mod tests {
                use super::*;
                #[test]
                fn goes() { Engine::new().go(); }
            }
        ''',
        "core/src/engine/parts.rs": "#[derive(Default)]\npub struct Wheel;\nimpl Wheel { pub(crate) fn turn(&self) {} }\n",
        "cli/Cargo.toml": '[package]\nname = "cli"\nversion = "0.1.0"\n[dependencies]\nmy-core = { path = "../core" }\nserde = "1"\n',
        "cli/src/main.rs": '''
            use my_core::{engine::Drive, Engine};
            use serde::Serialize;

            fn main() {
                let e = Engine::new();
                e.twice();
                println!("{}", helper(1));
            }
            fn helper(n: u8) -> u8 { n }
        ''',
    })
    engine, main = "core/src/engine.rs::Engine", "cli/src/main.rs::main"
    assert links(s) >= {
        f"{main} -> {engine}.new", f"{main} -> core/src/engine.rs::Drive.twice", f"{main} -> cli/src/main.rs::helper",
        f"{engine}.go -> core/src/engine/parts.rs::Wheel.turn", "core/src/engine.rs::Drive.twice -> core/src/engine.rs::Drive.go",
    }
    assert links(s, "inherit") == {f"{engine} -> core/src/engine.rs::Drive"}
    assert s.nodes["core/src/engine.rs::tests"]["form"] == "tests" and "core/src/engine.rs::tests.goes" not in s.nodes
    assert set(s.externals) == {"serde"} and not s.missing


def test_cpp():
    s = read({
        "include/shop/cart.h": '''
            #pragma once
            #include <vector>
            #define EXPORT __attribute__((visibility("default")))
            namespace shop {
            class EXPORT Cart {
             public:
              Cart();
              int total() const;
             private:
              int sum(int n) const;
            };
            int discount(int price);
            }  // namespace shop
        ''',
        "src/cart.cpp": '''
            #include "shop/cart.h"
            #include "missing.h"
            namespace shop {
            static int twice(int n) { return 2 * n; }
            Cart::Cart() {}
            int Cart::sum(int n) const { return n; }
            int Cart::total() const { return discount(sum(twice(1))); }
            int discount(int price) { return price - 1; }
            }
        ''',
        "src/main.cc": '''
            #include "shop/cart.h"
            #include "nlohmann/json.hpp"
            using shop::Cart;
            int main() {
              Cart cart;
              auto other = std::make_unique<shop::Cart>();
              return cart.total() + other->total() + shop::discount(3) + twice(4);
            }
        ''',
    })
    cart = "src/cart.cpp::Cart"
    assert links(s) == {
        f"{cart}.total -> {cart}.sum", f"{cart}.total -> src/cart.cpp::twice", f"{cart}.total -> src/cart.cpp::discount",
        "src/main.cc::main -> include/shop/cart.h::Cart", f"src/main.cc::main -> {cart}.total", "src/main.cc::main -> src/cart.cpp::discount",
    }
    assert s.nodes[cart]["form"] == "part" and s.nodes["include/shop/cart.h::Cart.total"]["form"] == "declaration"
    assert [m["text"] for m in s.missing] == ["missing.h"] and set(s.externals) == {"nlohmann"}


def test_cuda_and_plain_c():
    s = read({
        "k.cu": '''
            #include "k.h"
            __global__ void scale(float* x, int n) { x[0] *= n; }
            __host__ __device__ inline int up(int n) { return n + 1; }
            void run(float* x) { int blocks = up(1); scale<<<blocks, 64>>>(x, 2); }
        ''',
        "k.h": "void run(float* x);\n",
    })
    assert links(s) == {"k.cu::run -> k.cu::scale", "k.cu::run -> k.cu::up"}
    c = read({"a.h": "int add(int a, int b);\n", "a.c": '#include "a.h"\nint add(int a, int b) { return a + b; }\n', "m.c": '#include "a.h"\nint main(void) { return add(1, 2); }\n'})
    assert links(c) == {"m.c::main -> a.c::add"}
    assert {n["lang"] for n in c.nodes.values()} == {"c"}


def test_every_ending_has_a_language():
    names = {"a.py": "python", "a.pyi": "python", "a.ts": "typescript", "a.tsx": "typescript", "a.js": "javascript", "a.mjs": "javascript", "a.go": "go", "a.rs": "rust", "A.java": "java", "a.c": "c", "a.cc": "cpp", "a.hpp": "cpp", "a.cu": "cpp"}
    assert {p: lang.label_of(p) for p in names} == names
    assert lang.label_of("README.md") is None and lang.label_of("a.h", plain_c=True) == "c"
