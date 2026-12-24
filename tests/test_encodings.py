"""Git keeps names and contents as bytes, and in older repositories not all of them are UTF-8."""
import os
from pathlib import Path

import pytest

from codemap_diff import cli
from codemap_diff.extract import extract
from codemap_diff.markdown import markdown
from codemap_diff.report import page
from codemap_diff.source import from_repository

A = "def f():\n    return 1\n"
NAMES = {
    "한글/값.py".encode(): "한글/값.py",
    "한글/".encode() + "도표.txt".encode("cp949"): "한글/도표.txt",             # a folder named today, a file named on an older Windows
    "옛날.py".encode("cp949"): "옛날.py",
    b"caf\xe9.py": "caf\\xe9.py",
}


def test_names_in_other_encodings_can_be_read(repo):
    base = repo.commit("Start", {"a.py": "x = 1\n", "한글/a.py": ""})
    for name in NAMES:
        try:
            Path(os.fsdecode(os.path.join(os.fsencode(repo.folder), name))).write_text(A)
        except OSError:
            pytest.skip("this file system only holds names in UTF-8")
    repo.commit("Names", {})
    c = from_repository(repo.folder, base)
    assert c.status == dict.fromkeys(NAMES.values(), "A")
    assert set(c.head.sources) == {"a.py", "한글/a.py", "한글/값.py", "옛날.py", "caf\\xe9.py"}

    assert cli.main([str(repo.folder), "--base", base, "-f", "html,json,md", "-o", str(repo.folder.parent / "out")]) == 0
    diff = cli.compare(str(repo.folder), base)
    assert "옛날.py" in markdown(diff) and "옛날.py" in page(diff)
    assert {n["path"] for n in extract(repo.folder)["nodes"] if n["kind"] == "file"} == {"a.py", "한글/a.py", *NAMES.values()}


@pytest.mark.parametrize("encoding", ["utf-8", "cp949"])
def test_sources_in_other_encodings_can_be_read(repo, encoding):
    def java(argument):
        return f"/** 장바구니에 담긴 것의 개수. */\nclass Cart {{\n    int 개수({argument}) {{ return 1; }}\n}}\n".encode(encoding)

    file = repo.folder / "Cart.java"
    file.write_bytes(java(""))
    base = repo.commit("Start", {"a.py": A})
    file.write_bytes(java("int n"))
    repo.commit("Count", {})
    diff = cli.compare(str(repo.folder), base)
    (cart, count) = (s for s in diff["symbols"] if s["kind"] != "file")
    assert (cart["name"], cart["doc"]) == ("Cart", "장바구니에 담긴 것의 개수.")
    assert (count["name"], count["changes"], count["new"]["signature"]) == ("개수", ["signature"], "int 개수(int n)")
