"""Gets the two versions to compare: from a pull request URL, or from a local repository."""
from __future__ import annotations

import contextlib
import glob
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from . import lang
from .facts import decoded, readable

try:
    import fcntl
except ImportError:                           # Windows
    fcntl = None

# Files without lines that a person could read. There is no need to download them to see what changed.
BINARY = """7z a bin bmp bz2 ckpt db dll dylib exe gif gz h5 ico jar jpeg jpg lib mov mp3 mp4 npy npz o onnx otf pb pdf pickle pkl png pt pth
    pyc rar safetensors so tar tflite tgz ttf wasm webm webp whl woff woff2 xls xlsx xz zip zst""".split()
NAME = r"(?!\.{1,2}/)[\w.-]+"
PR_URL = re.compile(rf"^(?P<scheme>https?)://(?P<host>{NAME}(?::\d+)?)/(?P<owner>{NAME})/(?P<repo>{NAME})/pull/(?P<number>\d+)", re.A)


class SourceError(Exception):
    """Something the person running the tool can fix. The message is shown as it is, on a command line as well as on a web page."""


class BaseUnknown(SourceError):
    """What to compare with could not be told. Naming it helps."""


@dataclass
class Version:
    commit: str
    oids: dict[str, str]                      # path -> blob id, for every regular file
    sources: dict[str, bytes] = field(default_factory=dict)   # only files that can be read


@dataclass
class Change:
    base: Version
    head: Version
    renames: dict[str, str]                   # old path -> new path
    status: dict[str, str]                    # path -> A, M, D or R
    patch: dict[str, str] = field(default_factory=dict)      # path -> its changed lines as git shows them, also for files that are not read
    title: str = ""
    body: str = ""                            # what the author wrote about it
    url: str = ""
    repo: str = ""
    web: str = ""                             # address of the repository in a browser, for links to lines
    number: int | None = None
    author: str = ""
    base_name: str = ""
    head_name: str = ""
    notes: list[str] = field(default_factory=list)


def cache_dir() -> Path:
    root = os.environ.get("CODEMAP_CACHE") or os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "codemap-diff")
    return Path(root)


def cache_limit() -> int:
    """How many bytes the cache may take, in all."""
    megabytes = os.environ.get("CODEMAP_CACHE_MB") or "5000"
    if not megabytes.isdigit():
        raise SourceError(f"CODEMAP_CACHE_MB는 숫자로 적어 주세요: {megabytes}")
    return int(megabytes) * 1_000_000


class Git:
    def __init__(self, folder: str | Path):
        self.folder = str(folder)

    def run(self, *args: str, stdin: bytes | None = None, check: bool = True) -> bytes:
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
        done = subprocess.run(["git", "-C", self.folder, *args], input=stdin, capture_output=True, env=env)
        if check and done.returncode:
            message = done.stderr.decode("utf-8", "replace").strip().splitlines()
            raise SourceError(f"git {args[0]} 실패: {message[-1] if message else done.returncode}")
        return done.stdout if done.returncode == 0 else b""

    def line(self, *args: str, check: bool = True) -> str:
        return self.run(*args, check=check).decode("utf-8", "replace").strip()

    def commit(self, name: str) -> str:
        found = "" if name.startswith("-") else self.line("rev-parse", "--verify", "--quiet", f"{name}^{{commit}}", check=False)
        if not found:
            raise SourceError(f"커밋을 찾을 수 없습니다: {name}")
        return found


# -- pull requests ---------------------------------------------------------------------------------
def from_pull_request(url: str, base: str | None = None, remote: str | None = None, say=lambda text: None) -> Change:
    m = PR_URL.match(url)
    if not m:
        raise SourceError("PR 주소 형식이 아닙니다. 예: https://github.com/OWNER/REPO/pull/123")
    host, owner, repo, number = m["host"], m["owner"], m["repo"], int(m["number"])
    server = f"{'https' if host == 'github.com' else m['scheme']}://{host}"
    web = f"{server}/{owner}/{repo}"
    info = _pull_info(server, owner, repo, number)
    target, notes = base or (info or {}).get("base"), []
    folder = cache_dir() / "repos" / host / owner / f"{repo}.git"
    with _alone(folder):
        git = _mirror(folder, remote or f"{web}.git", f"{owner}/{repo}", say)
        say("PR 커밋을 받는 중")
        try:
            git.run("fetch", "--quiet", "--no-tags", "origin", f"+refs/pull/{number}/head:refs/codemap/{number}/head")
        except SourceError as e:
            raise SourceError(f"{owner}/{repo} PR #{number}의 커밋을 받지 못했습니다. PR 번호와 접근 권한을 확인해 주세요. ({e})") from None
        head = git.commit(f"refs/codemap/{number}/head")
        if target:
            tip, fork = _start(git, number, target, "" if base else info["base_sha"], head)
        else:
            git.run("fetch", "--quiet", "--no-tags", "origin", "+HEAD:refs/codemap/default")
            tip = git.commit("refs/codemap/default")
            fork = _fork_point(git, tip, head)
            target = _default_branch(git)
            notes.append(f"GitHub API에 연결하지 못해 대상 브랜치를 {target}(기본 브랜치)로 보았습니다. 다른 브랜치로 보낸 PR이면 비교가 맞지 않습니다.")
    title = (info or {}).get("title") or _title(git, tip, number, head)
    change = _between(git, fork, head, say)
    trim_copies(cache_limit() * 3 // 4)
    change.title, change.url, change.number = title, f"{web}/pull/{number}", number
    change.repo, change.web, change.author, change.body = f"{owner}/{repo}", web, (info or {}).get("author", ""), (info or {}).get("body", "")
    change.base_name, change.head_name = target, (info or {}).get("head") or f"PR #{number}"
    change.notes = notes
    return change


# -- the copies that are kept ------------------------------------------------------------------------
@contextlib.contextmanager
def _alone(folder: Path, wait: bool = True):
    """Two runs must not fetch into the same copy at once. Gives False if another one is at it and this one does not wait."""
    folder.parent.mkdir(parents=True, exist_ok=True)
    with open(f"{folder}.lock", "a") as lock:
        if fcntl:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
            except BlockingIOError:
                yield False
                return
            _clear_up(folder)
        yield True


def _clear_up(folder: Path):
    """Removes what a run that was killed left behind: half a clone, and locks of git that would stop every run after it."""
    for half in folder.parent.glob(f"{glob.escape(folder.name)}-*.half"):
        shutil.rmtree(half, ignore_errors=True)
    for lock in (*folder.glob("*.lock"), *(folder / "refs").rglob("*.lock"), *(folder / "reftable").glob("*.lock")):
        with contextlib.suppress(OSError):
            if time.time() - lock.stat().st_mtime > 10:            # git needs them for a moment only, also when it tidies up by itself
                lock.unlink()


def trim_copies(limit: int):
    """Keeps the copies below this many bytes. What was not used for longest goes first, and is fetched again when it is needed."""
    total = 0
    for folder in sorted((cache_dir() / "repos").glob("*/*/*.git"), key=_last_use, reverse=True):
        total += _size(folder)
        if total > limit and time.time() - _last_use(folder) > 3600:      # a run may still be reading from it
            with _alone(folder, wait=False) as mine:
                if mine:
                    gone = folder.with_name(f"{folder.name}-old.half")      # at once, so that a run never finds a part of it
                    folder.rename(gone)
                    shutil.rmtree(gone, ignore_errors=True)


def _last_use(folder: Path) -> float:
    try:
        return os.path.getmtime(f"{folder}.lock")
    except OSError:
        return 0


def _size(folder: Path) -> int:
    total = 0
    for place, _, names in os.walk(folder):
        for name in names:
            with contextlib.suppress(OSError):                     # git may be tidying up at this moment
                total += os.path.getsize(os.path.join(place, name))
    return total


def _mirror(folder: Path, remote: str, name: str, say) -> Git:
    """A bare copy that holds the history but only downloads the files it is asked for."""
    os.utime(f"{folder}.lock")
    if not (folder / "HEAD").exists():
        say(f"{name} 저장소를 처음 받는 중")
        with tempfile.TemporaryDirectory(prefix=f"{folder.name}-", suffix=".half", dir=folder.parent, ignore_cleanup_errors=True) as half:
            done = subprocess.run(
                ["git", "clone", "--quiet", "--bare", "--filter=tree:0", "--", remote, f"{half}/git"],
                capture_output=True, env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"},
            )
            if done.returncode:
                message = done.stderr.decode("utf-8", "replace").strip().splitlines()
                raise SourceError(f"{remote}를 받지 못했습니다. 주소와 git 접근 권한을 확인해 주세요. ({message[-1] if message else 'git clone 실패'})")
            os.replace(f"{half}/git", folder)
    git = Git(folder)
    if git.line("config", "--get", "remote.origin.url", check=False) != remote:      # the server moved, or is reached in another way
        git.run("config", "remote.origin.url", remote)
    return git


def _token(server: str) -> str | None:
    """The token that was made for this server. An address from someone else must lead a token neither elsewhere nor over an open line."""
    env = os.environ.get
    here = (env("GITHUB_SERVER_URL") or "https://github.com").rstrip("/")      # in GitHub Actions: the server it runs on
    if server == "https://github.com":
        return env("GH_TOKEN") or (env("GITHUB_TOKEN") if here == server else None)
    if server == f"https://{env('GH_HOST')}":
        return env("GH_ENTERPRISE_TOKEN") or env("GITHUB_ENTERPRISE_TOKEN")
    return env("GITHUB_TOKEN") or env("GH_TOKEN") if server == here else None


def _pull_info(server, owner, repo, number) -> dict | None:
    api = "https://api.github.com" if server == "https://github.com" else f"{server}/api/v3"
    token = _token(server)
    request = urllib.request.Request(f"{api}/repos/{owner}/{repo}/pulls/{number}", headers={"Accept": "application/vnd.github+json", "User-Agent": "codemap-diff"})
    if token:
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=15) as answer:
            return _about(json.load(answer))
    except (OSError, ValueError, KeyError, TypeError, urllib.error.URLError):
        return None


def _about(data: dict) -> dict:
    """What GitHub says about a pull request."""
    return {
        "title": data["title"], "author": (data.get("user") or {}).get("login", ""), "base": data["base"]["ref"], "base_sha": data["base"]["sha"],
        "head": data["head"]["label"] if data["head"].get("label") else data["head"]["ref"], "body": data.get("body") or "",
    }


def _run_for(commit: str) -> dict:
    """The pull request that this GitHub Actions run is about, when that is what was checked out."""
    try:
        with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as f:
            data = json.load(f)["pull_request"]
        if commit in (os.environ.get("GITHUB_SHA"), data["head"]["sha"]):
            return {**_about(data), "sha": data["head"]["sha"], "number": data["number"], "url": data["html_url"]}
    except (KeyError, TypeError, OSError, ValueError):
        pass
    return {}


def _default_branch(git: Git) -> str:
    for line in git.line("ls-remote", "--symref", "origin", "HEAD", check=False).splitlines():
        if line.startswith("ref: refs/heads/"):
            return line.split()[1].removeprefix("refs/heads/")
    return "HEAD"


def _start(git: Git, number: int, target: str, known: str, head: str) -> tuple[str, str]:
    """The last commit of the target branch, and the one that the pull request began from.

    GitHub names a commit of that branch too (known). It can be as old as the pull request although newer work of the branch was merged into
    it since, and would make that work look like a part of it. So it only counts where the branch is gone or does not tell.
    """
    ref, trouble = f"refs/codemap/{number}/base", None             # one for each pull request, because git cannot keep release beside release/1.0
    for name in (f"refs/heads/{target}", known):
        if name:
            try:
                git.run("fetch", "--quiet", "--no-tags", "origin", f"+{name}:{ref}")
                tip = git.commit(ref)
                return tip, _fork_point(git, tip, head)
            except SourceError as e:
                trouble = trouble or e
    if isinstance(trouble, BaseUnknown):
        raise trouble
    try:
        tip = git.commit(target)                                   # not a branch but a commit
    except SourceError:
        raise SourceError(f"대상 브랜치를 받지 못했습니다: {target} ({trouble})") from None
    return tip, _fork_point(git, tip, head)


def _fork_point(git: Git, tip: str, head: str) -> str:
    fork = git.line("merge-base", tip, head, check=False)
    if not fork:
        raise BaseUnknown("PR과 대상 브랜치의 공통 조상을 찾지 못했습니다.")
    if fork != head:
        return fork
    # Already merged. The first commit of the branch that has it is the merge: compare with the branch as it was just before.
    has_it = set(git.line("rev-list", "--ancestry-path", f"{head}..{tip}").split())
    merge = [c for c in git.line("rev-list", "--first-parent", f"{head}..{tip}").split() if c in has_it][-1:]
    before = git.line("merge-base", f"{merge[0]}^1", head, check=False) if merge else ""
    if before and before != head:
        return before
    raise BaseUnknown("이미 대상 브랜치에 들어간 커밋이라 비교할 시작점인 PR 이전 커밋을 찾지 못했습니다.")


def _title(git: Git, tip: str, number: int, head: str) -> str:
    merged = git.line("log", "-1", "--format=%s", "--fixed-strings", f"--grep=(#{number})", tip, check=False)
    if merged.endswith(f"(#{number})"):
        return merged[: -len(f"(#{number})")].strip()
    body = git.line("log", "-1", "--merges", "--format=%b", f"--grep=^Merge pull request #{number} from ", tip, check=False)
    if body:
        return body.splitlines()[0].strip()
    return git.line("log", "-1", "--format=%s", head)


# -- local repositories ----------------------------------------------------------------------------
def default_base(folder: str | Path) -> str:
    """The branch that work in this repository is usually compared with."""
    git = Git(folder)
    if not git.line("rev-parse", "--git-dir", check=False):
        raise SourceError(f"git 저장소가 아닙니다: {folder}")
    for name in (git.line("symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD", check=False), "origin/main", "origin/master", "main", "master"):
        if name and git.line("rev-parse", "--verify", "--quiet", f"{name}^{{commit}}", check=False):
            return name
    raise BaseUnknown("비교할 브랜치를 찾지 못했습니다.")


def from_repository(folder: str | Path, base: str, head: str = "HEAD", say=lambda text: None) -> Change:
    git = Git(folder)
    if not git.line("rev-parse", "--git-dir", check=False):
        raise SourceError(f"git 저장소가 아닙니다: {folder}")
    tip, new = git.commit(base), git.commit(head)
    pull = _run_for(new)
    if pull:                                                       # its own last commit, not the merge that GitHub made to test it
        new = git.line("rev-parse", "--verify", "--quiet", f"{pull['sha']}^{{commit}}", check=False) or new
    fork = git.line("merge-base", tip, new, check=False) or tip
    change = _between(git, fork, new, say)
    change.title = pull.get("title") or git.line("log", "-1", "--format=%s", new)
    change.base_name, change.head_name = pull.get("base", base), pull.get("head", head)
    change.number, change.url, change.author, change.body = pull.get("number"), pull.get("url", ""), pull.get("author", ""), pull.get("body", "")
    change.repo = Path(git.line("rev-parse", "--show-toplevel", check=False) or str(folder)).resolve().name
    origin = git.line("config", "--get", "remote.origin.url", check=False)
    m = re.match(r"^(?:(https?)://(?:[^@/]+@)?([^/]+)/|(?:ssh://git@([^/:]+)(?::\d+)?/|git@([^/:]+):))([^/]+)/(.+?)(?:\.git)?/?$", origin)
    if m:                                                          # the port of ssh says nothing about the one for browsers
        change.repo, change.web = f"{m[5]}/{m[6]}", f"{m[1] or 'https'}://{m[2] or m[3] or m[4]}/{m[5]}/{m[6]}"
    return change


def _between(git: Git, base: str, head: str, say) -> Change:
    say("파일 내용을 받는 중")
    old, new = _tree(git, base), _tree(git, head)
    wanted = {oid for tree in (old, new) for path, oid in tree.items() if lang.language_of(path) or lang.is_config(path)}
    data = _blobs(git, wanted)
    versions = [Version(c, t, {p: data[o] for p, o in t.items() if o in data and (lang.language_of(p) or lang.is_config(p))}) for c, t in ((base, old), (head, new))]
    renames, status = {}, {}
    fields = [readable(f) for f in git.run("diff", "--no-ext-diff", "-M", "--name-status", "-z", base, head).split(b"\0")]
    i = 0
    while i < len(fields) - 1:
        code = fields[i][:1]
        if code == "R":
            renames[fields[i + 1]] = fields[i + 2]
            status[fields[i + 2]] = "R"
            i += 3
        else:
            status[fields[i + 1]] = "M" if code == "T" else code
            i += 2
    return Change(versions[0], versions[1], renames, status, _patch(git, base, head))


def _patch(git: Git, base: str, head: str) -> dict[str, str]:
    """The changed lines of each file. There are none for binary files, for files that only moved, and for those over 2 MB."""
    left_out = [f":(top,exclude,icase)*.{ending}" for ending in BINARY]
    text = git.run("-c", "core.bigFileThreshold=2m", "diff-tree", "-r", "-M", "-p", "--no-ext-diff", "--no-textconv", base, head, "--", *left_out)
    out = {}
    for part in re.split(rb"^diff --git ", text, flags=re.M)[1:]:
        if m := re.search(rb"^--- (.+)\n\+\+\+ (.+)\n(?=@@ )", part, re.M):
            name = m[1] if m[2] == b"/dev/null" else m[2]
            if name.startswith(b'"'):
                name = name[1:-1].decode("unicode_escape").encode("latin-1")      # git escapes such a name, byte by byte
            path = readable(name.removesuffix(b"\t")[2:])
            lines = decoded(part[m.end():])
            out[path] = out.get(path, "") + (part[m.end():].decode("utf-8", "replace") if lines is None else lines)
    return out


def _tree(git: Git, commit: str) -> dict[str, str]:
    out = {}
    for record in git.run("ls-tree", "-r", "-z", commit).split(b"\0"):
        if record:
            meta, path = record.split(b"\t", 1)
            mode, kind, oid = meta.split()
            if kind == b"blob" and mode != b"120000":              # neither links nor submodules
                out[readable(path)] = oid.decode()
    return out


def _blobs(git: Git, oids: set[str]) -> dict[str, bytes]:
    if not oids:
        return {}
    ordered = sorted(oids)
    if git.line("config", "--get", "remote.origin.promisor", check=False) == "true":
        # Ask for everything that is missing at once; one by one would take minutes.
        listing = git.run("cat-file", "--batch-all-objects", "--batch-check=%(objectname)").decode().split()
        have = set(listing)
        missing = [o for o in ordered if o not in have]
        for at in range(0, len(missing), 20000):
            git.run(
                "-c", "fetch.negotiationAlgorithm=noop", "fetch", "origin", "--no-tags", "--no-write-fetch-head", "--recurse-submodules=no",
                "--filter=blob:none", "--stdin", stdin="\n".join(missing[at: at + 20000]).encode() + b"\n", check=False,
            )
    raw = git.run("cat-file", "--batch", stdin="\n".join(ordered).encode() + b"\n")
    out, at = {}, 0
    while at < len(raw):
        end = raw.index(b"\n", at)
        head = raw[at:end].split()
        if len(head) < 3:                                          # "<oid> missing"
            at = end + 1
            continue
        size = int(head[2])
        out[head[0].decode()] = raw[end + 1: end + 1 + size]
        at = end + 2 + size
    return out
