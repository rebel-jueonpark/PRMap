"""Small repositories written down in the tests themselves, read and compared like real ones."""
import hashlib
import subprocess
import textwrap

import pytest

from codemap_diff.compare import Comparison
from codemap_diff.extract import build, parse_all
from codemap_diff.result import to_dict
from codemap_diff.source import Change, Version


def clean(files):
    return {path: textwrap.dedent(text).lstrip("\n").encode() for path, text in files.items()}


def read(files, keep=True):
    """The structure of {path: source}."""
    sources = clean(files)
    facts, skipped = parse_all(sources, jobs=1, keep=set(sources) if keep else set())
    return build(facts, sorted(sources), skipped, sources)


def links(structure, *kinds):
    """Edges as short text: "a.py::f -> b.py::g"."""
    return {f"{a} -> {b}" for kind, a, b in structure.edges if kind in (kinds or ("call",))}


def change(base, head, renames=None):
    renames = renames or {}
    versions = []
    for files in (base, head):
        sources = clean(files)
        versions.append(Version("0" * 40, {p: hashlib.sha1(s).hexdigest() for p, s in sources.items()}, sources))
    old, new = versions[0].oids, versions[1].oids
    status = {p: "D" for p in old if p not in new and p not in renames}
    status |= {p: "R" if p in renames.values() else "A" for p in new if p not in old}
    status |= {p: "M" for p in new if p in old and old[p] != new[p]}
    return Change(*versions, renames, status, title="A change", base_name="main", head_name="topic")


def compared(base, head, renames=None):
    c = change(base, head, renames)
    edited = {p for p, s in c.status.items() if s != "D" and c.base.oids.get({n: o for o, n in c.renames.items()}.get(p, p)) != c.head.oids.get(p)}
    return Comparison(read(base), read(head), c.renames, edited)


def diff(base, head, renames=None):
    """The finished document for two versions of a repository."""
    return to_dict(change(base, head, renames), compared(base, head, renames))


def what(c):
    """What happened to each definition: {id: status or changes}."""
    return {k: "+".join(n["changes"]) or n["status"] for k, n in c.nodes.items() if (n["new"] or n["old"])["kind"] != "file"}


def finding(document, kind):
    return [i["text"] for f in document["findings"] if f["kind"] == kind for i in f["items"]]


class Repo:
    """A git repository in a temporary folder."""

    def __init__(self, folder):
        self.folder = folder
        folder.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Tester")
        self.git("config", "user.email", "tester@example.invalid")
        self.git("config", "uploadpack.allowFilter", "true")
        self.git("config", "uploadpack.allowAnySHA1InWant", "true")

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.folder), *args], check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, message, files, remove=()):
        for path, text in files.items():
            target = self.folder / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(textwrap.dedent(text).lstrip("\n"))
        for path in remove:
            (self.folder / path).unlink()
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEMAP_CACHE", str(tmp_path / "cache"))
    for name, value in (("COUNT", "1"), ("KEY_0", "protocol.file.allow"), ("VALUE_0", "always")):      # let git treat the folder like a server
        monkeypatch.setenv(f"GIT_CONFIG_{name}", value)
    return Repo(tmp_path / "origin")
