"""Writes the comparison as one HTML file that needs nothing else, not even a network."""
from __future__ import annotations

import html
import json
from importlib.resources import files

ABOUT = (
    "코드 변경(PR) 하나가 저장소의 구조를 어떻게 바꾸는지 보여 주는 지도입니다. 컴포넌트, 파일, 클래스와 함수의 세 단계로 보고, "
    "변경 전과 변경 후를 오가며 새로 생기거나 없어진 의존을 확인합니다. 코드 구조 비교, 아키텍처 diff, code map."
)


def page(diff: dict, embedded: bool = False) -> str:
    """embedded leaves out the heading, for a page that shows this one in a frame below a heading of its own."""
    here = files(__package__) / "report"
    names = ("page.html", "page.css", "explain.js", "page.js", "dagre.min.js", "dagre.LICENSE.txt")
    text = {name: (here / name).read_text("utf-8") for name in names}
    library = text["dagre.min.js"].split("\n//# sourceMappingURL")[0].replace("/*! For license information please see dagre.min.js.LEGAL.txt */", "")
    name = f"{diff['title']} · 구조 비교" if diff.get("title") else "구조 비교"
    data = json.dumps(diff, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    out = text["page.html"]
    for key, value in (
        ("title", html.escape(name)), ("about", html.escape(ABOUT)), ("css", text["page.css"]), ("look", "embedded" if embedded else "whole"),
        ("dagre", f"/* @dagrejs/dagre 3.1.5 */\n{text['dagre.LICENSE.txt'].strip()}\n{library.strip()}"), ("js", text["explain.js"] + text["page.js"]), ("data", data),
    ):
        before, after = out.split("{{" + key + "}}", 1)
        out = before + value + after
    return out
