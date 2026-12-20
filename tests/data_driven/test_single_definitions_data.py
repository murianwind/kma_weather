"""데이터 드리븐: 함께 쓰는 판단·상수가 한 파일에만 정의되는지 — 표 single_definitions.csv 만 고치면 이름이 늘어난다."""
import ast
from pathlib import Path

import pytest

from testkit.tables import read_csv, table_params

PACKAGE_DIR = Path(__file__).resolve().parents[2] / "custom_components" / "kma_weather"


def top_level_names(tree):
    """모듈 최상위에서 정의한 함수·클래스·변수 이름 (앞의 _ 는 떼고 본다)."""
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield node.name.lstrip("_")
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            yield from (t.id.lstrip("_") for t in targets if isinstance(t, ast.Name))


def defined_in(name):
    """통합 패키지(하위 폴더 포함)에서 name 을 최상위에 정의한 파일들 (패키지 기준 경로)."""
    return [str(path.relative_to(PACKAGE_DIR)) for path in sorted(PACKAGE_DIR.rglob("*.py"))
            if name in top_level_names(ast.parse(path.read_text(encoding="utf-8")))]


@pytest.mark.parametrize("row", table_params(read_csv("single_definitions.csv"), lambda r: r["이름"]))
def test_shared_name_is_defined_once(row):
    """
    [Given] 여러 모듈이 함께 쓰는 이름과 그 정의 파일
    [When]  통합의 모든 파일(하위 폴더 포함)에서 그 이름의 최상위 정의를 찾는다
    [Then]  정의 파일 한 곳에만 있다
    """
    assert defined_in(row["이름"]) == [row["정의_파일"]]
