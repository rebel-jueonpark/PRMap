"""The page and the short text. Names come from other people's code and must never act as markup."""
import json
import re

from conftest import diff

from codemap_diff.markdown import markdown
from codemap_diff.report import page

NASTY = "</script><img src=x onerror=alert(1)> @someone ![x](http://evil.example/p.png) `tick` | <!--"


def nasty():
    base = {"a.py": "def f(a): ...\n", "b.py": "from a import f\nf(1)\n"}
    head = {"a.py": 'def f(a, b="</script><script>alert(1)</script>`@all`"): ...\n', "b.py": "from a import f, g\nf(1)\n", "w<b>.py": "class K:\n    pass\n"}
    d = diff(base, head)
    d.update(title=NASTY, web="https://github.com/acme/shop", url="https://github.com/acme/shop/pull/7", number=7, author="<i>")
    return d


def test_the_page_is_one_file_and_names_stay_text():
    d = nasty()
    text = page(d)
    data = re.search(r'<script type="application/json" id="data">(.*?)</script>', text, re.S)[1]
    assert json.loads(data)["title"] == NASTY and json.loads(data) == json.loads(json.dumps(d))
    assert text.count("<script") == 3 and "<img src=x" not in text
    assert not re.search(r"""(?:src|href)=["']?https?:|@import|url\(["']?https?:""", text)
    assert "innerHTML" not in text and re.search(r"<title>[^<]*</title>", text)


def test_inside_another_page_the_heading_is_left_out():
    d = nasty()
    whole, inside = page(d), page(d, embedded=True)
    assert '<body class="whole">' in whole and '<body class="embedded">' in inside
    assert whole.replace('<body class="whole">', '<body class="embedded">') == inside and ".embedded header { display: none }" in inside


def test_the_short_text_cannot_mention_or_embed():
    text = markdown(nasty())
    title = text.splitlines()[0]
    assert "@someone" not in title and "\\!\\[x\\]" in title and "\\<img" in title
    outside = re.sub(r"`[^`\n]*`", "", "\n".join(line for line in text.splitlines()[1:] if not line.startswith("  c")))
    assert "@all" not in outside and "<script" not in outside


def test_the_short_text_says_what_changed():
    text = markdown(nasty())
    assert "없는 것을 import함 (1)" in text and "[b.py:1](https://github.com/acme/shop/blob/" in text
    assert "`f` 시그니처 변경: `def f(a)` →" in text


def test_long_lists_are_cut_and_say_so():
    many = "".join(f"def f{i}(): ...\n" for i in range(200))
    text = markdown(diff({"a.py": "x = 1\n"}, {"a.py": "x = 1\n", "b.py": many, "c.py": many}))
    assert "외 188개" in text and len(text) < 4000
