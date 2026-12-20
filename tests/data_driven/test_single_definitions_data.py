"""데이터 드리븐: 함께 쓰는 판단·상수가 한 파일에만 정의되는지 — 표 single_definitions.csv 만 고치면 이름이 늘어난다."""
import ast
from pathlib import Path

import pytest

from testkit.tables import read_csv, table_params

PACKAGE_DIR = Path(__file__).resolve().parents[2] / "custom_components" / "kma_weather"


def _target_names(target):
    """대입 대상에서 이름들: a = …, a, b = …, [a, b] = …"""
    if isinstance(target, ast.Name):
        yield target.id
    elif isinstance(target, (ast.Tuple, ast.List)):
        for element in target.elts:
            yield from _target_names(element)


def _definitions(statements):
    """문장 목록에서 정의한 이름. 최상위의 if/try 블록 안 정의(조건부 정의)도 본다."""
    for node in statements:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield node.name
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                yield from _target_names(target)
        elif isinstance(node, ast.AnnAssign):
            yield from _target_names(node.target)
        elif isinstance(node, ast.If):
            yield from _definitions(node.body + node.orelse)
        elif isinstance(node, ast.Try):
            yield from _definitions(node.body + node.orelse + node.finalbody
                                    + [n for handler in node.handlers for n in handler.body])


def top_level_names(tree):
    """모듈 최상위에서 정의한 함수·클래스·변수 이름 (앞의 _ 는 떼고 본다).

    import(별칭 포함)는 정의가 아니라 가져다 쓰는 것이므로 세지 않는다. 함수·클래스 안의 정의도 세지 않는다.
    """
    return {name.lstrip("_") for name in _definitions(tree.body)}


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
    found = defined_in(row["이름"])
    assert found == [row["정의_파일"]], (
        f"{row['이름']} 은 {row['정의_파일']} 한 곳에만 정의해야 합니다. 정의한 곳: {found or '없음(표의 이름 확인)'}")


@pytest.mark.parametrize(("source", "expected"), [
    ("def _is_mobile_entity(x): ...", {"is_mobile_entity"}),
    ("A, (B, _C) = 1, (2, 3)\nD: int = 4", {"A", "B", "C", "D"}),
    ("try:\n    import x\n    E = 1\nexcept ImportError:\n    F = 2\nif True:\n    def g(): ...", {"E", "F", "g"}),
    ("from .const import is_mobile_entity as _x\ndef h():\n    inner = 1", {"h"}),
], ids=["앞의 _ 는 떼고", "튜플 언패킹·주석 대입", "if/try 안의 조건부 정의", "import 와 함수 안 정의는 아님"])
def test_top_level_names(source, expected):
    """
    [Given] 여러 방식으로 이름을 정의한 소스
    [When]  최상위 정의 이름을 찾는다
    [Then]  함수·클래스·대입(언패킹 포함)과 if/try 안 정의를 찾고, import 와 함수 안 정의는 세지 않는다
    """
    assert top_level_names(ast.parse(source)) == expected
