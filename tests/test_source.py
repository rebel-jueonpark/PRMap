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
        data = {"title": "Add c to the shop", "body": more.get("body"), "user": {"login": "kim"}, "base": {"ref": more.get("ref", "main"), "sha": more.get("sha", "")}, "head": {"ref": "topic", "label": "kim:topic"}}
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


def test_what_changed_is_also_there_to_be_read(pull, monkeypatch):
    c = from_pull_request(URL, remote=pull.address)
    assert (c.body, list(c.patch)) == ("", ["b.py", "c.py", "old.py"])
    assert c.patch["b.py"] == "@@ -1,2 +1,3 @@\n def f():\n     return 1\n+# end\n"
    for body in (None, "Because of #5"):
        monkeypatch.setattr(urllib.request, "urlopen", answer(sha=pull.moved_on, body=body))
        assert from_pull_request(URL, remote=pull.address).body == (body or "")


def test_every_file_keeps_its_own_changes(repo):
    lines = "1\n2\n3\n4\n5\n"
    base = repo.commit("Start", {"a b.txt": "one\n", 'q"uote.txt': "one\n", "from.txt": lines, "turns.txt": "text\n", "gone.md": "# Gone\n", "mode.sh": "echo\n"})
    (repo.folder / "image.png").write_bytes(b"\x89PNG\0\0")
    (repo.folder / "값.txt").write_bytes("장바구니\n".encode("cp949"))
    (repo.folder / "turns.txt").unlink()
    (repo.folder / "turns.txt").symlink_to("a b.txt")
    (repo.folder / "mode.sh").chmod(0o755)
    repo.git("mv", "from.txt", "to.txt")
    repo.commit("Change", {"a b.txt": "two\n", 'q"uote.txt': "diff --git a/x b/x\n", "to.txt": lines + "6\n"}, remove=["gone.md"])
    c = from_repository(repo.folder, base)
    assert c.patch == {
        "a b.txt": "@@ -1 +1 @@\n-one\n+two\n",
        'q"uote.txt': "@@ -1 +1 @@\n-one\n+diff --git a/x b/x\n",
        "to.txt": "@@ -3,3 +3,4 @@\n 3\n 4\n 5\n+6\n",
        "gone.md": "@@ -1 +0,0 @@\n-# Gone\n",
        "값.txt": "@@ -0,0 +1 @@\n+장바구니\n",
        "turns.txt": "@@ -1 +0,0 @@\n-text\n@@ -0,0 +1 @@\n+a b.txt\n\\ No newline at end of file\n",
    }
    assert set(c.status) - set(c.patch) == {"image.png", "mode.sh"}, "no line of these changed"


def test_pictures_and_the_like_are_not_downloaded(repo, monkeypatch):
    monkeypatch.setattr(urllib.request, "urlopen", offline)
    picture = repo.folder / "Photo.PNG"
    picture.write_bytes(b"\x89PNG\0\1")
    repo.commit("Start", {"notes.md": "one\n"})
    repo.git("checkout", "-q", "-b", "topic")
    picture.write_bytes(b"\x89PNG\0\2")
    push(repo, {"notes.md": "two\n"})
    c = from_pull_request(URL, remote=f"file://{repo.folder}")
    assert set(c.status) == {"notes.md", "Photo.PNG"} and set(c.patch) == {"notes.md"}
    copy = source.Git(source.cache_dir() / "repos/github.com/acme/shop.git")
    there = copy.line("cat-file", "--batch-all-objects", "--batch-check=%(objectname)").split()
    assert c.head.oids["notes.md"] in there and c.head.oids["Photo.PNG"] not in there


@pytest.mark.parametrize(("address", "clone", "api"), [
    ("http://git.corp:3000/acme/shop/pull/7", "http://git.corp:3000/acme/shop.git", "http://git.corp:3000/api/v3/repos/acme/shop/pulls/7"),
    ("https://git.corp/acme/shop/pull/7", "https://git.corp/acme/shop.git", "https://git.corp/api/v3/repos/acme/shop/pulls/7"),
    ("http://github.com/acme/shop/pull/7", "https://github.com/acme/shop.git", "https://api.github.com/repos/acme/shop/pulls/7"),
])
def test_a_server_is_reached_the_way_its_address_says(pull, monkeypatch, address, clone, api):
    monkeypatch.setattr(urllib.request, "urlopen", reply := answer())
    monkeypatch.setenv("GIT_CONFIG_COUNT", "2")
    monkeypatch.setenv("GIT_CONFIG_KEY_1", f"url.{pull.address}.insteadOf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_1", clone)
    c = from_pull_request(address)
    assert reply.request.full_url == api and c.title == "Add c to the shop"
    assert (c.web, c.url) == (clone.removesuffix(".git"), clone.removesuffix(".git") + "/pull/7")


def test_after_a_merge_commit_the_change_is_still_seen(pull):
    pull.git("merge", "-q", "--no-ff", "-m", "Merge pull request #7 from kim/topic\n\nAdd c to the shop", "topic")
    c = from_pull_request(URL, remote=pull.address)
    assert (c.base.commit, c.head.commit) == (pull.start, pull.pr) and set(c.status) == {"b.py", "c.py", "old.py"}
    assert c.title == "Add c to the shop"


def test_work_of_others_that_was_merged_in_does_not_count(pull, monkeypatch):
    monkeypatch.setattr(urllib.request, "urlopen", answer(sha=pull.start))                                  # GitHub names the commit from when it was opened
    pull.git("checkout", "-q", "topic")
    pull.git("merge", "-q", "--no-edit", "main")
    pull.git("update-ref", "refs/pull/7/head", "topic")
    pull.git("checkout", "-q", "main")
    for merged in (False, True):
        if merged:
            pull.git("merge", "-q", "--no-ff", "-m", "Merge pull request #7 from kim/topic", "topic")
            pull.commit("Later", {"a.py": A * 3})
        c = from_pull_request(URL, remote=pull.address)
        assert c.base.commit == pull.moved_on and set(c.status) == {"b.py", "c.py", "old.py"}


def test_what_github_names_counts_where_the_branch_does_not_tell(pull, monkeypatch):
    monkeypatch.setattr(urllib.request, "urlopen", answer(ref="release", sha=pull.moved_on))
    c = from_pull_request(URL, remote=pull.address)                                                          # that branch is gone
    assert (c.base.commit, c.base_name) == (pull.start, "release")
    pull.git("branch", "release", "topic")                                                                   # merged without a commit that says so
    assert from_pull_request(URL, remote=pull.address).base.commit == pull.start


def test_the_base_that_was_asked_for_counts_most(pull, monkeypatch):
    monkeypatch.setattr(urllib.request, "urlopen", answer(sha=pull.start))
    pull.git("branch", "earlier", "topic")
    pull.git("checkout", "-q", "topic")
    pull.commit("More", {"d.py": A})
    pull.git("update-ref", "refs/pull/7/head", "topic")
    pull.git("checkout", "-q", "main")
    for base in ("earlier", pull.pr):                                                                        # a branch, and a commit
        c = from_pull_request(URL, base, remote=pull.address)
        assert (c.base.commit, c.base_name, set(c.status)) == (pull.pr, base, {"d.py"})
    with pytest.raises(SourceError, match="nowhere"):
        from_pull_request(URL, "nowhere", remote=pull.address)


def test_a_target_can_follow_one_whose_name_it_begins_with(pull):
    for branch in ("release", "release/1.0"):
        pull.git("branch", branch, pull.moved_on)
        assert from_pull_request(URL, branch, remote=pull.address).base.commit == pull.start
        pull.git("branch", "-D", branch)


def test_only_the_command_line_speaks_of_its_options(pull, tmp_path, capsys):
    assert "--" not in from_pull_request(URL, remote=pull.address).notes[0]
    assert cli.main([URL, "--remote", pull.address, "-o", str(tmp_path)]) == 0
    assert "--base로 지정할 수" in capsys.readouterr().err
    pull.git("branch", "-m", "main", "trunk")
    with pytest.raises(SourceError) as e:
        cli.compare(str(pull.folder))
    assert "--" not in str(e.value)
    assert cli.main([str(pull.folder), "-o", str(tmp_path)]) == 1
    assert "--base로 지정해" in capsys.readouterr().err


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


@pytest.mark.parametrize(("origin", "web"), [
    ("git@github.com:acme/shop.git", "https://github.com/acme/shop"),
    ("https://kim:secret@github.com/acme/shop", "https://github.com/acme/shop"),
    ("https://git.corp:8443/acme/shop.git", "https://git.corp:8443/acme/shop"),
    ("http://git.corp:3000/acme/shop.git", "http://git.corp:3000/acme/shop"),
    ("ssh://git@git.corp:2222/acme/shop.git", "https://git.corp/acme/shop"),
])
def test_links_lead_to_the_server_the_repository_came_from(pull, origin, web):
    pull.git("remote", "add", "origin", origin)
    c = from_repository(pull.folder, "main", "topic")
    assert (c.repo, c.web) == ("acme/shop", web)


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
    servers = ("https://github.com", "https://git.corp", "http://git.corp", "https://evil.example")
    monkeypatch.setenv("GITHUB_TOKEN", "a")
    assert [source._token(s) for s in servers] == ["a", None, None, None]
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://git.corp")
    assert [source._token(s) for s in servers] == [None, "a", None, None]
    monkeypatch.setenv("GITHUB_SERVER_URL", "http://git.corp/")                    # in the clear only where that is how the server is run
    assert [source._token(s) for s in servers] == [None, None, "a", None]
    monkeypatch.setenv("GH_HOST", "ghe.corp")
    monkeypatch.setenv("GH_ENTERPRISE_TOKEN", "e")
    assert [source._token(s) for s in ("https://ghe.corp", "http://ghe.corp")] == ["e", None]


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


def test_reading_the_code_needs_neither_git_nor_a_network(pull, monkeypatch):
    import pickle
    whole = cli.compare(URL, remote=pull.address)
    change = pickle.loads(pickle.dumps(cli.fetch(URL, remote=pull.address)))
    monkeypatch.setattr(source.subprocess, "run", offline)
    assert cli.compare(change) == whole and whole["number"] == 7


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
