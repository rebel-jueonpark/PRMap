# codemap-diff

저장소의 구조를 코드에서 직접 읽어 내고, PR이 그 구조를 어떻게 바꾸는지 비교하는 도구입니다. (만드는 중)

- `codemap_diff.extract.extract(root, jobs=None) -> dict`: 폴더 하나의 구조 (`codemap.structure/1`)
- 코드는 읽기만 하고 실행하지 않습니다. 심볼릭 링크는 따라가지 않습니다.
- 지금은 Python만 읽습니다. 다른 언어의 파일은 `kind: "file"`, `lang: null`로만 나옵니다.
