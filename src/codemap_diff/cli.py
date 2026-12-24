"""The command line."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from . import __version__
from .source import PR_URL, BaseUnknown, SourceError

FORMATS = ("html", "json", "md")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="codemap-diff", description="PR이 저장소의 구조를 어떻게 바꾸는지 지도로 보여 줍니다.")
    ap.add_argument("target", help="PR 주소, 또는 내 컴퓨터에 있는 git 저장소 폴더")
    ap.add_argument("--base", help="비교할 대상. PR이면 대상 브랜치, 폴더면 브랜치나 커밋 (폴더일 때 기본값: 원격의 기본 브랜치)")
    ap.add_argument("--head", default="HEAD", help="폴더일 때 바뀐 쪽의 브랜치나 커밋 (기본값: HEAD)")
    ap.add_argument("--remote", help="PR 저장소를 받을 git 주소. 사내 GitHub를 ssh로 받을 때 씁니다")
    ap.add_argument("-o", "--out", default=".", help="결과를 둘 폴더 (기본값: 현재 폴더)")
    ap.add_argument("-f", "--format", default="html", help="html, json, md 가운데 필요한 것을 쉼표로 이어서 (기본값: html)")
    ap.add_argument("--structure", action="store_true", help="비교하지 않고 폴더 하나의 구조만 JSON으로 저장")
    ap.add_argument("--jobs", type=int, help="동시에 쓸 프로세스 수")
    ap.add_argument("--version", action="version", version=__version__)
    args = ap.parse_args(argv)
    formats = [f.strip() for f in args.format.split(",") if f.strip()]
    if unknown := [f for f in formats if f not in FORMATS]:
        ap.error(f"모르는 형식입니다: {', '.join(unknown)} (쓸 수 있는 형식: {', '.join(FORMATS)})")

    def say(text):
        print(f"  {text}", file=sys.stderr, flush=True)

    try:
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        if args.structure:
            return _structure(args, out)
        diff = compare(args.target, args.base, args.head, args.remote, args.jobs, say)
        for path in write(diff, out, formats):
            print(path)
        for line in diff["headline"]:
            say(f"- {line}")
        for note in diff["notes"]:
            say(f"{note} --base로 지정할 수 있습니다.")
    except SourceError as e:
        print(f"오류: {e}{' --base로 지정해 주세요.' if isinstance(e, BaseUnknown) else ''}", file=sys.stderr)
        return 1
    return 0


def compare(target, base: str | None = None, head: str = "HEAD", remote: str | None = None, jobs: int | None = None, say=lambda text: None) -> dict:
    """The comparison for a pull request address, a local repository, or what fetch() gave for one of them, as plain data."""
    from .pipeline import analyse
    from .result import to_dict
    from .source import Change

    change = target if isinstance(target, Change) else fetch(target, base, head, remote, say)
    return to_dict(change, analyse(change, say, jobs))


def fetch(target: str, base: str | None = None, head: str = "HEAD", remote: str | None = None, say=lambda text: None):
    """Both versions of the code. Only this step uses git, the network and tokens, so the code can be read in a process that has none of them."""
    from .source import default_base, from_pull_request, from_repository

    if PR_URL.match(target):
        return from_pull_request(target, base, remote, say)
    if re.match(r"^https?://", target):
        raise SourceError("PR 주소 형식이 아닙니다. 예: https://github.com/OWNER/REPO/pull/123")
    return from_repository(target, base or default_base(target), head, say)


def write(diff: dict, folder: Path, formats) -> list[Path]:
    name = re.sub(r"[^\w.-]+", "-", f"{diff['repo'].rsplit('/', 1)[-1] or 'diff'}-{diff['number'] or diff['head']['commit'][:7]}")
    written = []
    for f in formats:
        if f == "html":
            from .report import page
            text = page(diff)
        elif f == "json":
            text = json.dumps(diff, ensure_ascii=False, separators=(",", ":"))
        else:
            from .markdown import markdown
            text = markdown(diff)
        path = folder / f"{name}.{f}"
        path.write_text(text, "utf-8")
        written.append(path)
    return written


def _structure(args, out: Path) -> int:
    from .extract import extract

    root = Path(args.target)
    if not root.is_dir():
        raise SourceError(f"폴더가 없습니다: {root}")
    path = out / f"{root.resolve().name}-structure.json"
    path.write_text(json.dumps(extract(root, args.jobs), ensure_ascii=False, separators=(",", ":")), "utf-8")
    print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
