"""Remembers what was read from a file, so that the next pull request of a repository is quick."""
from __future__ import annotations

import contextlib
import pickle
import sqlite3
import zlib
from dataclasses import replace
from hashlib import blake2b
from pathlib import Path

from . import facts as facts_module
from . import lang
from .facts import Facts


def _reader_version() -> str:
    """Changes whenever the code that reads files changes, which makes old entries useless."""
    h = blake2b(digest_size=8)
    here = Path(facts_module.__file__).parent
    for p in [here / "facts.py", *sorted((here / "lang").glob("*.py"))]:
        if p.name != "rules.py":
            h.update(p.read_bytes())
    return h.hexdigest()


class FactsCache:
    """It only saves time, so nothing that goes wrong with it stops a run."""

    def __init__(self, folder: Path, limit: int):
        folder.mkdir(parents=True, exist_ok=True)
        self.version = _reader_version()
        self.file = folder / "facts.sqlite"
        self.db = sqlite3.connect(self.file, timeout=30)
        with self._harmless():
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("CREATE TABLE IF NOT EXISTS facts (oid TEXT, lang TEXT, version TEXT, data BLOB, PRIMARY KEY (oid, lang))")
            self.db.execute("DELETE FROM facts WHERE version != ?", (self.version,))
            self.db.commit()
            if self.file.stat().st_size > limit:                   # to read everything again once is cheaper than to keep track of what is used
                self.db.execute("DELETE FROM facts")
                self.db.commit()
                self.db.execute("VACUUM")

    @contextlib.contextmanager
    def _harmless(self):
        try:
            yield
        except sqlite3.OperationalError:                           # busy, or the disk is full
            pass
        except sqlite3.DatabaseError:                              # damaged: this run goes without, the next one starts a new file
            self.db.close()
            for end in ("", "-wal", "-shm"):
                self.file.with_name(self.file.name + end).unlink(missing_ok=True)
            self.db = sqlite3.connect(":memory:")

    def close(self):
        self.db.close()

    def load(self, oids: dict[str, str]) -> dict[str, Facts]:
        """Facts by path, for the paths whose content has been read before."""
        wanted: dict[tuple[str, str], list[str]] = {}
        for path, oid in oids.items():
            wanted.setdefault((oid, lang.language_of(path)), []).append(path)
        out, keys = {}, list(wanted)
        with self._harmless():
            for at in range(0, len(keys), 400):
                part = keys[at: at + 400]
                rows = self.db.execute(f"SELECT oid, lang, data FROM facts WHERE oid IN ({','.join('?' * len(part))})", [k[0] for k in part])
                for oid, language, data in rows:
                    paths = wanted.get((oid, language))
                    if paths:
                        f = pickle.loads(zlib.decompress(data))
                        for path in paths:
                            out[path] = f if f.path == path else replace(f, path=path)
        return out

    def save(self, oids: dict[str, str], facts: dict[str, Facts]):
        rows = [(oids[p], f.lang, self.version, zlib.compress(pickle.dumps(f, 5), 1)) for p, f in facts.items() if p in oids]
        with self._harmless():
            self.db.executemany("INSERT OR REPLACE INTO facts VALUES (?, ?, ?, ?)", rows)
            self.db.commit()
