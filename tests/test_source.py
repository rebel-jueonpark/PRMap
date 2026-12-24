"""Pull requests and local repositories, with real git and without the network."""
import io
import json
import os
import time
import urllib.request

import pytest

from codemap_diff import cli, source
from codemap_diff.cache import FactsCache
from codemap_diff.extract import parse_one
from codemap_diff.source import SourceError, from_pull_request, from_repository

A = "def f():\n    return 1\n"
URL = "https://github.com/acme/shop/pull/7"


@pytest.fixture
def pull(repo, monkeypatch):
    """A repository with pull request 7: made from an older main, which has moved on since."""
    monkeypatch.setattr(urllib.request, "urlopen", offline)
    repo.address = f"file://{repo.folder}"
    repo.start = repo.commit("Start", {"a.py": A, "b.py": A, "old.py": A * 5})
    repo.git("checkout", "-q", "-b", "topic")
    repo.pr = repo.commit("Add c", {"c.py": "from a import f\n\nf()\n", "b.py": A + "# end\n"}, remove=["old.py"])
    repo.git("update-ref", "refs/pull/7/head", "topic")
    repo.git("checkout", "-q", "main")
    repo.moved_on = repo.commit("Something else", {"a.py": A * 2})
    return repo


def offline(*args, **kwargs):
    raise OSError("no network in tests")


def answer(**more):
    def reply(request, timeout=None):
        reply.request = request
        data = {"title": "Add c to the shop", "user": {"login": "kim"}, "base": {"ref": "main", "sha": more.get("sha", "")}, "head": {"ref": "topic", "label": "kim:topic"}}
        return io.BytesIO(json.dumps(data).encode())
    return reply


def test_a_pull_request_is_compared_with_where_it_left_the_branch(pull):
    c = from_pull_request(URL, remote=pull.address)
    assert (c.base.commit, c.head.commit) == (pull.start, pull.pr)
    assert c.status == {"b.py": "M", "c.py": "A", "old.py": "D"}
    assert c.head.sources["c.py"].startswith(b"from a") and c.base_name == "main" and c.title == "Add c"
    assert "GitHub API" in c.notes[0]


def test_what_the_api_knows_is_used(pull, monkeypatch):
    reply = answer(sha=pull.moved_on)
    monkeypatch.setattr(urllib.request, "urlopen", reply)
    monkeypatch.setenv("GH_TOKEN", "secret")
    c = from_pull_request(URL, remote=pull.address)
    assert (c.title, c.author, c.base_name, c.head_name, c.notes) == ("Add c to the shop", "kim", "main", "kim:topic", [])
    assert reply.request.full_url == "https://api.github.com/repos/acme/shop/pulls/7"
    assert reply.request.unredirected_hdrs["Authorization"] == "Bearer secret" and "Authorization" not in reply.request.headers


def test_after_a_merge_commit_the_change_is_still_seen(pull):
    pull.git("merge", "-q", "--no-ff", "-m", "Merge pull request #7 from kim/topic\n\nAdd c to the shop", "topic")
    c = from_pull_request(URL, remote=pull.address)
    assert (c.base.commit, c.head.commit) == (pull.start, pull.pr) and set(c.status) == {"b.py", "c.py", "old.py"}
    assert c.title == "Add c to the shop"


def test_after_a_squash_the_title_comes_from_the_branch(pull):
    pull.git("merge", "-q", "--squash", "topic")
    pull.commit("Add c to the shop (#7)", {})
    c = from_pull_request(URL, remote=pull.address)
    assert c.base.commit == pull.start and c.title == "Add c to the shop"


def test_new_commits_on_a_pull_request_are_fetched(pull):
    from_pull_request(URL, remote=pull.address)
    later = push(pull, {"d.py": A})
    assert from_pull_request(URL, remote=pull.address).head.commit == later


def push(pull, files):
    """One more commit on the pull request."""
    pull.git("checkout", "-q", "topic")
    commit = pull.commit("More", files)
    pull.git("update-ref", "refs/pull/7/head", "topic")
    pull.git("checkout", "-q", "main")
    return commit


def test_an_unknown_pull_request_says_so(pull):
    with pytest.raises(SourceError, match="PR #8의 커밋을 받지 못했습니다"):
        from_pull_request(URL.replace("7", "8"), remote=pull.address)


def test_a_local_repository(pull):
    c = from_repository(pull.folder, "main", "topic")
    assert c.base.commit == pull.start and c.title == "Add c" and c.repo == "origin"
    pull.git("remote", "add", "origin", "git@github.com:acme/shop.git")
    c = from_repository(pull.folder, "main", "topic")
    assert (c.repo, c.web) == ("acme/shop", "https://github.com/acme/shop")


def test_a_github_actions_run_knows_its_pull_request(pull, monkeypatch, tmp_path):
    pull.git("checkout", "-q", "--detach", "main")
    pull.git("merge", "-q", "--no-ff", "-m", "Merge 1234567 into 89abcde", "topic")                       # what actions/checkout gives
    merge = pull.git("rev-parse", "HEAD").strip()
    event = {"title": "Add c to the shop", "user": {"login": "kim"}, "number": 7, "html_url": URL, "base": {"ref": "main", "sha": pull.moved_on},
             "head": {"ref": "topic", "label": "kim:topic", "sha": pull.pr}}
    (tmp_path / "event.json").write_text(json.dumps({"pull_request": event}))
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(tmp_path / "event.json"))
    monkeypatch.setenv("GITHUB_SHA", merge)
    c = from_repository(pull.folder, "main")
    assert (c.base.commit, c.head.commit) == (pull.start, pull.pr)
    assert (c.title, c.author, c.number, c.url, c.base_name, c.head_name) == ("Add c to the shop", "kim", 7, URL, "main", "kim:topic")
    c = from_repository(pull.folder, pull.start, pull.moved_on)                                            # some other comparison
    assert (c.title, c.number, c.head.commit) == ("Something else", None, pull.moved_on)


def test_renames_are_followed_and_links_are_not(repo):
    base = repo.commit("Start", {"a.py": A * 9})
    (repo.folder / "link.py").symlink_to("/etc/passwd")
    repo.git("mv", "a.py", "b.py")
    head = repo.commit("Move", {})
    c = from_repository(repo.folder, base, head)
    assert c.renames == {"a.py": "b.py"} and set(c.head.oids) == {"b.py"}


def test_a_token_only_goes_to_its_own_server(monkeypatch):
    for name in ("GH_TOKEN", "GITHUB_TOKEN", "GITHUB_SERVER_URL", "GH_HOST", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GITHUB_TOKEN", "a")
    assert [source._token(h) for h in ("github.com", "git.corp", "evil.example")] == ["a", None, None]
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://git.corp")
    assert [source._token(h) for h in ("github.com", "git.corp", "evil.example")] == [None, "a", None]
    monkeypatch.setenv("GH_HOST", "ghe.corp")
    monkeypatch.setenv("GH_ENTERPRISE_TOKEN", "e")
    assert source._token("ghe.corp") == "e"


@pytest.mark.parametrize("url", ["https://github.com/../x/pull/1", "https://a@evil/x/y/pull/1", "https://github.com/x/y", "https://github.com/x/y/issues/1"])
def test_odd_addresses_are_refused(url, tmp_path, capsys):
    assert cli.main([url, "-o", str(tmp_path)]) == 1
    assert "PR 주소 형식이 아닙니다" in capsys.readouterr().err


def test_the_command_line(pull, tmp_path, capsys):
    out = tmp_path / "out"
    assert cli.main([str(pull.folder), "--base", "main", "--head", "topic", "-f", "html,json,md", "-o", str(out)]) == 0
    names = sorted(p.name for p in out.iterdir())
    assert names == [f"origin-{pull.pr[:7]}.{e}" for e in ("html", "json", "md")]
    assert json.loads((out / names[1]).read_text())["schema"] == "codemap.diff/1"
    assert cli.main([str(pull.folder), "--structure", "-o", str(out)]) == 0
    assert json.loads((out / "origin-structure.json").read_text())["schema"] == "codemap.structure/1"
    assert cli.main([str(tmp_path / "nothing"), "-o", str(out)]) == 1 and "git 저장소가 아닙니다" in capsys.readouterr().err


def test_a_second_run_reads_unchanged_files_from_the_cache(pull, monkeypatch):
    first = cli.compare(str(pull.folder), "main", "topic")
    from codemap_diff import extract
    read = []
    real = extract.parse_one
    monkeypatch.setattr(extract, "parse_one", lambda job: read.append(job[0]) or real(job))
    assert cli.compare(str(pull.folder), "main", "topic") == first
    assert "a.py" not in read and {"b.py", "c.py"} <= set(read)


def test_a_run_that_was_killed_does_not_stop_the_next(pull):
    from_pull_request(URL, remote=pull.address)
    copy = source.cache_dir() / "repos/github.com/acme/shop.git"
    for left in ("config.lock", "packed-refs.lock", "refs/codemap/7/head.lock"):
        (copy / left).touch()
        os.utime(copy / left, (time.time() - 60,) * 2)
    half, neighbour = copy.with_name("shop.git-x1.half"), copy.with_name("shop.git-x1.git")
    for folder in (half, neighbour):
        (folder / "git").mkdir(parents=True)
    later = push(pull, {"d.py": A})
    assert from_pull_request(URL, remote=pull.address).head.commit == later
    assert not half.exists() and neighbour.exists() and not list(copy.rglob("*.lock"))


def test_a_server_can_move(pull, tmp_path):
    from_pull_request(URL, remote=pull.address)
    pull.folder = pull.folder.rename(tmp_path / "elsewhere")
    later = push(pull, {"d.py": A})
    assert from_pull_request(URL, remote=f"file://{pull.folder}").head.commit == later


def test_the_copies_used_last_are_kept(pull, monkeypatch):
    monkeypatch.setattr(urllib.request, "urlopen", offline)
    copies = {}
    for hours, name in enumerate(("now", "today", "before")):
        from_pull_request(URL.replace("shop", name), remote=pull.address)
        copies[name] = source.cache_dir() / f"repos/github.com/acme/{name}.git"
        os.utime(f"{copies[name]}.lock", (time.time() - hours * 7200,) * 2)
    one = source._size(copies["now"])
    source.trim_copies(int(one * 2.5))
    assert [c.exists() for c in copies.values()] == [True, True, False]
    source.trim_copies(0)
    assert [c.exists() for c in copies.values()] == [True, False, False], "a run may still be reading from it"
    assert from_pull_request(URL.replace("shop", "before"), remote=pull.address).head.commit == pull.pr


def test_the_limit_of_the_cache_can_be_set(pull, monkeypatch):
    seen = []
    monkeypatch.setattr(source, "trim_copies", seen.append)
    from_pull_request(URL, remote=pull.address)
    monkeypatch.setenv("CODEMAP_CACHE_MB", "100")
    from_pull_request(URL, remote=pull.address)
    assert seen == [3_750_000_000, 75_000_000]
    monkeypatch.setenv("CODEMAP_CACHE_MB", "a lot")
    with pytest.raises(SourceError, match="숫자로"):
        from_pull_request(URL, remote=pull.address)


def test_trouble_with_what_was_read_before_does_not_stop_a_run(pull, tmp_path):
    first = cli.compare(str(pull.folder), "main", "topic")
    file = source.cache_dir() / "facts.sqlite"
    file.write_bytes(b"damaged" * 1000)
    assert cli.compare(str(pull.folder), "main", "topic") == first and not file.exists()
    assert cli.compare(str(pull.folder), "main", "topic") == first and file.exists()

    facts = {f"{i}.py": parse_one((f"{i}.py", A.encode() * 200, False)) for i in range(50)}
    names = {path: path for path in facts}
    cache = FactsCache(tmp_path, limit=10**9)
    cache.db.execute("PRAGMA max_page_count = 10")                          # as if the disk were full
    cache.save(names, facts)
    assert cache.load(names) == {}
    cache.close()
    cache = FactsCache(tmp_path, limit=10**9)
    cache.save(names, facts)
    assert cache.load(names) == facts
    cache.close()
    size = (tmp_path / "facts.sqlite").stat().st_size
    cache = FactsCache(tmp_path, limit=1000)
    assert cache.load(names) == {}
    cache.close()
    assert (tmp_path / "facts.sqlite").stat().st_size < size


def test_runs_at_the_same_time_do_not_disturb_each_other(pull):
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(6) as pool:
        found = list(pool.map(lambda _: from_pull_request(URL, remote=pull.address).head.commit, range(6)))
    assert found == [pull.pr] * 6
