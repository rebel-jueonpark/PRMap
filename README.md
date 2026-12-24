# PRMap

PR 하나가 저장소의 구조를 어떻게 바꾸는지 보여 주는 도구입니다. 명령 이름은 `codemap-diff`입니다. 변경 전과 변경 후의 코드에서 구조를 직접 읽어 비교하고, 달라진 것만 지도로 그립니다.

[CodeMap](https://github.com/gaojie058/code-map)처럼 큰 그림에서 작은 그림으로 내려가며 봅니다. 다만 CodeMap은 LLM이 그림을 매번 새로 그리기 때문에 두 그림을 비교할 수 없어서, 이 도구는 코드를 파서로 읽습니다. 같은 PR이면 언제 돌려도 결과가 같고, LLM이나 토큰은 쓰지 않습니다. CodeMap의 코드는 들어 있지 않습니다.

## 나오는 것

| 형식 | 쓰임 |
|---|---|
| `html` | 브라우저로 여는 지도. 파일 하나로 되어 있고 인터넷 연결이 필요 없습니다. |
| `md` | PR 댓글이나 LLM 입력으로 쓰는 짧은 요약 |
| `json` | 다른 프로그램에서 쓰는 전체 결과 (`codemap.diff/1`) |

지도에는 세 단계가 있습니다.

1. **컴포넌트**: 폴더 단위의 묶음과 그 사이의 의존
2. **파일**: 파일 사이의 import
3. **클래스·함수**: 호출, 상속, 시그니처 변경

`변경 전`, `겹쳐 보기`, `변경 후`를 오갈 수 있습니다. 상자나 화살표를 누르면 근거가 되는 코드 줄이 나오고, GitHub 저장소면 그 줄로 가는 링크가 붙습니다.

## 설치와 사용

Python 3.10 이상과 git이 필요합니다.

```bash
pip install git+https://github.com/rebel-jueonpark/PRMap

# GitHub PR
codemap-diff https://github.com/vllm-project/vllm/pull/72818

# 내 컴퓨터의 저장소: 지금 브랜치를 origin/main과 비교
codemap-diff . --base origin/main

# 지도와 요약을 함께, 다른 폴더에
codemap-diff https://github.com/OWNER/REPO/pull/123 -f html,md -o result
```

- 비교하는 두 시점은 GitHub의 "Files changed"와 같습니다. PR이 대상 브랜치에서 갈라져 나온 커밋과 PR의 마지막 커밋입니다.
- 비공개 저장소는 이 컴퓨터의 git이 받을 수 있으면 됩니다. PR 제목과 대상 브랜치는 `GH_TOKEN`이 있으면 GitHub API에서 읽고, 없으면 git 기록에서 찾습니다. 토큰은 그 토큰의 서버에만 보냅니다.
- 사내 GitHub도 PR 주소를 그대로 넣으면 됩니다. ssh로 받아야 하면 `--remote git@HOST:OWNER/REPO.git`을 붙입니다.
- 받은 저장소와 읽은 결과는 `~/.cache/codemap-diff`에 둡니다. 지워도 되고, `CODEMAP_CACHE`로 옮길 수 있습니다. 다른 사람이 쓸 수 있는 폴더로는 옮기지 마세요. 합쳐서 5GB를 넘으면 오래 안 쓴 것부터 스스로 지웁니다. 한도는 `CODEMAP_CACHE_MB`로 바꿉니다.

## 읽는 언어

| 언어 | 확장자 | import를 푸는 방법 |
|---|---|---|
| Python | `.py` `.pyi` | 패키지, 상대 import, `__init__.py`의 재수출 |
| TypeScript, JavaScript | `.ts` `.tsx` `.js` `.jsx` `.mjs` 등 | `tsconfig`의 `paths`, 워크스페이스 패키지와 `exports`, `require` |
| Go | `.go` | `go.mod`의 모듈 이름, 패키지 |
| Java | `.java` | 패키지, 같은 패키지의 클래스, static import |
| Rust | `.rs` | `Cargo.toml`의 crate, `mod`와 `use` |
| C, C++, CUDA | `.c` `.h` `.cc` `.cpp` `.hpp` `.cu` 등 | `#include`, 네임스페이스, 선언과 정의 잇기 |

다른 파일은 구조를 읽지 않고, 바뀐 파일 목록에만 나옵니다.

## 먼저 확인할 점

비교 결과에서 규칙으로 찾은 것입니다. 추측이 아니라 코드에서 확인되는 것만 나옵니다.

- 없는 것을 import함, 삭제된 함수를 아직 부르는 것으로 보임
- 바뀐 시그니처와 맞지 않는 호출, 새 추상 메서드를 구현하지 않은 하위 클래스, 인자가 달라진 재정의 (Python)
- 새로 생긴 순환 import, 처음 쓰는 외부 패키지
- 참고: 서로 의존하게 된 컴포넌트, 새로 생기거나 없어진 컴포넌트 의존, 예전 경로로 더는 쓸 수 없는 공개 이름, 상위 타입 변경, 여러 곳에서 부르는 함수의 변경

## 얼마나 맞나

그린 호출 연결을 각 언어의 타입 검사기나 컴파일러가 말하는 답과 맞춰 보았습니다 (2026년 12월 23일). "맞음"은 이 도구가 그린 연결 가운데 맞는 비율이고, "찾음"은 실제 연결 가운데 이 도구가 그린 비율입니다. 저장소 안의 호출만 셌습니다.

| 언어 | 답을 준 도구 | 프로젝트 | 맞음 | 찾음 |
|---|---|---|---|---|
| Python | mypy | vLLM (`vllm/` 약 10만 8천 곳) | 99.9% | 98.3% |
| | | httpx, black, rich, flask | 99.9% 이상 | 97~99% |
| Go | go/types | GitHub CLI, gin, raft | 99.6% 이상 | 97~98% |
| | | chi | 97.6% | 93.8% |
| Java | javac | guava, commons-lang | 99.4% 이상 | 98~99% |
| TypeScript | tsc | TanStack Query | 99.5% | 95.2% |
| | | hono | 99.4% | 71.6% |
| C, C++ | clang | LevelDB, Redis | 99.8% | 89~92% |
| | | llama.cpp | 99.3% | 76.0% |
| | | DuckDB | 99.0% | 57.6% |
| Rust | rust-analyzer | mini-redis, fd | 99.3% 이상 | 89~97% |

찾음이 낮은 곳에는 이유가 있습니다. hono는 콜백 인자의 타입을 추론해야 알 수 있는 호출(`app.get('/', c => c.text())`)이 많습니다. C와 C++에서 빠진 것은 대부분 연산자(`a = b`, `a == b`)이거나 매크로를 펼쳐야 보이는 호출입니다. 이 둘을 빼고 세면 llama.cpp와 DuckDB에서 97% 정도를 찾습니다. JavaScript는 TypeScript와 같은 방식으로 읽지만 따로 재지 않았고, 비공개 저장소에서도 아직 재지 않았습니다.

C와 C++의 `#include`는 프로젝트 8개를 실제로 빌드할 때 쓰인 파일과 비교했고, 14,893개가 모두 같았습니다.

정의가 바뀌었는지(이름, 시그니처, 본문, 데코레이터)는 vLLM의 실제 커밋 24개에서 Python의 `ast`가 말하는 답과 7,336번 비교해 모두 같았습니다.

## 한계

- 코드만 보고 정할 수 있는 연결만 그립니다. 이름만 같은 호출은 잇지 않으므로, 실행 중에 정해지는 호출(`getattr`, 의존성 주입, 함수 포인터 등)은 빠집니다. 변수의 타입으로 추정한 연결에는 표시가 붙습니다.
- C와 C++의 매크로는 펼치지 않습니다. 매크로로 문법을 바꾸는 코드는 일부를 못 읽을 수 있습니다. PR에서 바뀐 파일 가운데 일부만 읽은 것은 지도와 요약에 따로 적습니다.
- 이름이 같고 인자만 다른 함수(오버로드)는 하나로 묶어서 봅니다.
- 한 함수의 여러 블록에서 같은 이름을 서로 다른 변수로 쓰면 그 변수로 부르는 연결이 빠지거나 틀릴 수 있습니다. chi의 숫자가 낮은 이유입니다.
- 2MB가 넘는 파일과 압축된(minified) 코드는 읽지 않습니다.
- 함수나 클래스가 이동했는지는 이름과 코드가 얼마나 같은지로 판단합니다. 많이 고치면서 옮기면 삭제와 추가로 나옵니다.

## PR이 올 때마다 돌리기

GitHub Actions 예시입니다. 요약은 실행 결과 화면에 나오고, 지도는 내려받을 수 있습니다. 둘 다 PR의 제목과 번호, 작성자를 보여 줍니다. 코드를 읽기만 하므로 외부에서 온 PR에도 안전하고, 쓰기 권한이 필요 없습니다.

```yaml
name: 구조 비교
on: pull_request
permissions:
  contents: read
jobs:
  codemap:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
        with:
          fetch-depth: 0
      - uses: actions/setup-python@v7
        with:
          python-version: "3.12"
      - run: pip install git+https://github.com/rebel-jueonpark/PRMap
      - run: codemap-diff . --base "origin/$GITHUB_BASE_REF" -f html,md -o codemap
      - run: cat codemap/*.md >> "$GITHUB_STEP_SUMMARY"
      - uses: actions/upload-artifact@v7
        with:
          name: codemap
          path: codemap/*.html
```

PR 댓글로도 남기려면 `permissions`에 `pull-requests: write`를 넣고 다음 단계를 더합니다. 이 계정(github-actions)이 PR에 마지막으로 쓴 댓글을 고쳐 쓰므로, 댓글을 다는 다른 워크플로가 있으면 `--edit-last --create-if-none`을 빼세요. 포크에서 온 PR에서는 GitHub이 쓰기 권한을 주지 않아 이 단계가 실패합니다.

```yaml
      - run: gh pr comment "$PR" --edit-last --create-if-none --body-file codemap/*.md
        env:
          PR: ${{ github.event.pull_request.html_url }}
          GH_TOKEN: ${{ github.token }}
```

## 다른 프로그램에서 쓰기

```python
from codemap_diff.extract import extract
from codemap_diff.cli import compare
from codemap_diff.markdown import markdown
from codemap_diff.report import page

structure = extract("/path/to/repo")                        # 저장소 하나의 구조 (codemap.structure/1)
diff = compare("https://github.com/OWNER/REPO/pull/123")    # PR 하나의 비교 (codemap.diff/1)
summary, html = markdown(diff), page(diff)
```

서버처럼 남의 코드를 계속 읽는 곳에서는 두 단계로 나누는 편이 안전합니다. git과 네트워크, 토큰은 `fetch`에서만 쓰므로, 코드를 읽는 `compare`는 토큰이 없는 다른 프로세스에서 돌릴 수 있습니다. `fetch`가 돌려준 값은 `pickle`로 넘깁니다.

```python
from codemap_diff.cli import compare, fetch
from codemap_diff.source import SourceError

try:
    change = fetch("https://github.com/OWNER/REPO/pull/123")
except SourceError as e:
    print(e)                                                 # 사람에게 그대로 보여 줘도 되는 문구
else:
    diff = compare(change)
```

`fetch`가 돌려준 값에는 지도에 쓰지 않는 것도 들어 있습니다. `change.body`는 PR 설명이고, `change.patch`는 파일마다 바뀐 줄입니다. 구조를 읽지 않는 파일의 변경도 `patch`에는 있고, 바이너리와 2MB가 넘는 파일은 빠집니다.

구조 문서는 `nodes`(file, class, function, method)와 `edges`(import, inherit, call), `externals`, `missing`, `skipped`로 되어 있습니다. 노드의 `form`은 구조체, 인터페이스, 트레잇처럼 클래스가 실제로 무엇인지 알려 주고, `lang`은 `python, typescript, javascript, go, rust, java, c, cpp` 가운데 하나입니다. C와 C++에서 `form`이 `declaration`인 노드는 선언이고, 그 코드가 저장소에 있으면 코드 쪽 노드의 id가 `definition`에 들어 있습니다. 호출은 선언이 아니라 코드 쪽으로 이어집니다. 순서는 늘 같습니다.

비교 지도를 다른 웹 화면 안에 넣을 때는 `page(diff, embedded=True)`로 제목 줄을 뺀 페이지를 만들어 `<iframe sandbox="allow-scripts allow-popups allow-popups-to-escape-sandbox">`에 넣습니다. 지도에는 남의 코드에서 온 이름이 들어 있으므로 이렇게 떼어 두는 편이 안전합니다. 마지막 값은 지도에서 연 GitHub 화면이 보통 탭처럼 동작하게 합니다.

바깥 화면이 LLM을 쓸 수 있다면 이 지도에 "설명 만들기" 버튼을 둘 수 있습니다. 지도는 네트워크를 쓰지 않으므로 바깥 화면에 메시지(`postMessage`)로 설명이 있는지 묻고, 답이 오면 버튼을 보여 줍니다. 답이 없으면 아무것도 달라지지 않습니다. 주고받는 값은 `src/codemap_diff/report/explain.js` 맨 위에 적혀 있습니다. 파일로 만든 지도는 묻지 않습니다.

## 개발

```bash
git clone https://github.com/rebel-jueonpark/PRMap
cd PRMap
pip install -e ".[test]"
pytest
```

지도의 배치에는 [dagre](https://github.com/dagrejs/dagre) 3.1.5(MIT)를 씁니다. 라이선스 전문은 `src/codemap_diff/report/dagre.LICENSE.txt`와 만들어진 HTML 안에 있습니다.
