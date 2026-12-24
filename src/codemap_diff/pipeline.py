"""From two versions of a repository to a comparison."""
from __future__ import annotations

from . import lang
from .cache import FactsCache
from .compare import Comparison
from .extract import Structure, build, no_gc, parse_all
from .source import Change, Version, cache_dir, cache_limit


@no_gc
def analyse(change: Change, say=lambda text: None, jobs: int | None = None, use_cache: bool = True) -> Comparison:
    base, head = change.base, change.head
    differ = {p for p, o in base.oids.items() if head.oids.get(p) != o} | {p for p, o in head.oids.items() if base.oids.get(p) != o}
    cache = FactsCache(cache_dir(), cache_limit() // 4) if use_cache else None
    say("이전 구조를 읽는 중")
    old = _read(base, differ, cache, {}, jobs)
    say("이후 구조를 읽는 중")
    new = _read(head, differ, cache, {p: f for p, f in old.facts.items() if p not in differ}, jobs)
    if cache:
        cache.close()
    say("두 구조를 비교하는 중")
    before = {new_path: old_path for old_path, new_path in change.renames.items()}
    edited = {p for p, s in change.status.items() if s != "D" and base.oids.get(before.get(p, p)) != head.oids.get(p)}
    return Comparison(old, new, change.renames, edited)


def _read(version: Version, differ: set[str], cache: FactsCache | None, shared: dict, jobs) -> Structure:
    known = dict(shared)
    if cache:
        known.update(cache.load({p: version.oids[p] for p in version.sources if lang.language_of(p) and p not in differ and p not in known}))
    facts, skipped = parse_all(version.sources, jobs, known, keep=differ)
    fresh = {p: f for p, f in facts.items() if p not in known and p not in differ}
    if cache and fresh:
        cache.save(version.oids, fresh)
    return build(facts, sorted(version.oids), skipped, version.sources)
