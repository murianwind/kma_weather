"""데이터 드리븐: Home Assistant 이름을 정식 모듈에서 가져오는지 — 표 import_sources.csv 만 고치면 이름이 늘어난다."""
import ast
from pathlib import Path

import pytest

from testkit.tables import read_csv, table_params

PACKAGE_DIR = Path(__file__).resolve().parents[2] / "custom_components" / "kma_weather"


def imported_from(name):
    """통합 패키지에서 `from <모듈> import <name>` 으로 name 을 가져오는 곳들: [(파일, 모듈)]."""
    found = []
    for path in sorted(PACKAGE_DIR.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and any(alias.name == name for alias in node.names):
                found.append((path.name, node.module))
    return found


@pytest.mark.parametrize("row", table_params(read_csv("import_sources.csv"), lambda r: r["이름"]))
def test_home_assistant_names_come_from_public_module(row):
    """
    [Given] Home Assistant 이름과 그 정식 모듈
    [When]  통합의 모든 파일에서 그 이름을 가져오는 import 를 찾는다
    [Then]  모두 정식 모듈에서 가져온다
    """
    wrong = [(file, module) for file, module in imported_from(row["이름"]) if module != row["정식_모듈"]]
    assert wrong == [], f"{row['이름']} 은 {row['정식_모듈']} 에서 가져와야 합니다: {wrong}"
