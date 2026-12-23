"""Groups files into the boxes of the overview map.

Like a file tree where only the folders touched by the change are open: a folder with changed
files is a component of its own, and everything beside it stays closed as one component.
"""
from __future__ import annotations

from collections import Counter
from posixpath import dirname


class Partition:
    def __init__(self, paths, hot_files, limit: int = 14):
        hot = {dirname(p) for p in hot_files}
        closed: set[str] = set()
        while len(hot) > limit:
            deepest = max(_depth(d) for d in hot)
            parents = Counter(dirname(d) for d in hot if _depth(d) == deepest and d)
            if not parents:
                break
            parent = min(parents, key=lambda p: (-parents[p], p))
            if parent == "":
                break                                    # only top folders are left: nothing to gain
            hot = {d for d in hot if not _under(parent, d)} | {parent}
            closed = {d for d in closed if not _under(parent, d)} | {parent}
        self.hot, self.closed = hot, closed
        self.above = set()                               # folders with an open folder somewhere below
        for d in hot:
            while d:
                d = dirname(d)
                self.above.add(d)
        self._known: dict[str, str] = {}

    def of(self, path: str) -> str:
        folder = dirname(path)
        if folder not in self._known:
            self._known[folder] = self._find(folder)
        return self._known[folder]

    def _find(self, folder: str) -> str:
        a = folder
        while a:
            if a in self.closed:
                return a
            a = dirname(a)
        if folder in self.hot or folder in self.above:
            return folder
        best = folder
        while best:
            parent = dirname(best)
            if parent in self.above or parent in self.hot or parent == "":
                return best
            best = parent
        return best


def _depth(folder: str) -> int:
    return folder.count("/") + 1 if folder else 0


def _under(parent: str, folder: str) -> bool:
    return folder == parent or folder.startswith(parent + "/")
