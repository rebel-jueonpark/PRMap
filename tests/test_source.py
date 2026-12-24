"""Pull requests and local repositories, with real git and without the network."""
import io
import json
import urllib.request

import pytest

from codemap_diff import cli, source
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


def test_after_a_squash_the_title_comes_from_the_branch(pull):
    pull.git("merge", "-q", "--squash", "topic")
    pull.commit("Add c to the shop (#7)", {})
    c = from_pull_request(URL, remote=pull.address)
    assert c.base.commit == pull.start and c.title == "Add c to the shop"


def test_new_commits_on_a_pull_request_are_fetched(pull):
    from_pull_request(URL, remote=pull.address)
    pull.git("checkout", "-q", "topic")
    later = pull.commit("More", {"d.py": A})
    pull.git("update-ref", "refs/pull/7/head", "topic")
    pull.git("checkout", "-q", "main")
    assert from_pull_request(URL, remote=pull.address).head.commit == later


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


def test_a_second_run_reads_unchanged_files_from_the_cache(pull, monkeypatch):
    first = cli.compare(str(pull.folder), "main", "topic")
    from codemap_diff import extract
    read = []
    real = extract.parse_one
    monkeypatch.setattr(extract, "parse_one", lambda job: read.append(job[0]) or real(job))
    assert cli.compare(str(pull.folder), "main", "topic") == first
    assert "a.py" not in read and {"b.py", "c.py"} <= set(read)


def test_runs_at_the_same_time_do_not_disturb_each_other(pull):
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(6) as pool:
        found = list(pool.map(lambda _: from_pull_request(URL, remote=pull.address).head.commit, range(6)))
    assert found == [pull.pr] * 6
