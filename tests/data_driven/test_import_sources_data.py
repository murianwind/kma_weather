"""데이터 드리븐: Home Assistant 이름을 정식 모듈에서 가져오는지 — 표 import_sources.csv 만 고치면 이름이 늘어난다."""
import ast
from pathlib import Path

import pytest

from testkit.tables import read_csv, table_params

PACKAGE_DIR = Path(__file__).resolve().parents[2] / "custom_components" / "kma_weather"


def _module_aliases(tree):
    """모듈 이름으로 쓰이는 이름 → 실제 모듈. `import a.b as c` 는 c, `from a import b` 는 b(=a.b)."""
    aliases = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                aliases[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                aliases[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return aliases


def _dotted(node):
    """a.b.c 형태의 식을 문자열로. 이름과 속성만으로 된 식이 아니면 None."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return f"{base}.{node.attr}" if base else None
    return None


def _imports(imported, node, name):
    """`from <모듈> import <imported>` 가 name 을 들여올 수 있는지: 그 이름이거나 Home Assistant 모듈의 와일드카드."""
    return imported == name or (imported == "*" and (node.module or "").startswith("homeassistant."))


def uses_of(name, source):
    """소스에서 name 을 가져오거나 모듈 속성으로 쓰는 곳의 모듈 목록.

    `from <모듈> import name` 과 `from <모듈> import *` 은 그 모듈, `<모듈 별칭>.name` 은 별칭이 가리키는 모듈이다.
    Home Assistant 모듈(homeassistant.*)의 와일드카드는 name 을 실제로 들여오는지 알 수 없어도 그 모듈에서 가져올 수
    있는 것으로 본다. 다른 모듈(상대 import 포함)의 와일드카드는 Home Assistant 이름을 들여오지 않으므로 보지 않는다.
    """
    tree = ast.parse(source)
    aliases = _module_aliases(tree)
    modules = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and any(_imports(alias.name, node, name) for alias in node.names):
            modules.append(node.module)
        elif isinstance(node, ast.Attribute) and node.attr == name:
            owner = _dotted(node.value)
            if owner:
                head, _, rest = owner.partition(".")
                modules.append(".".join(filter(None, [aliases.get(head, head), rest])))
    return modules


def package_uses(name):
    """통합 패키지(하위 폴더 포함) 전체에서 name 을 쓰는 곳: [(파일, 모듈)]."""
    return [(str(path.relative_to(PACKAGE_DIR)), module)
            for path in sorted(PACKAGE_DIR.rglob("*.py"))
            for module in uses_of(name, path.read_text(encoding="utf-8"))]


@pytest.mark.parametrize("row", table_params(read_csv("import_sources.csv"), lambda r: r["이름"]))
def test_home_assistant_names_come_from_public_module(row):
    """
    [Given] Home Assistant 이름과 그 정식 모듈
    [When]  통합의 모든 파일에서 그 이름을 가져오거나 모듈 속성으로 쓰는 곳을 찾는다
    [Then]  쓰는 곳이 있고(표의 오타·쓰지 않는 이름 방지), 모두 정식 모듈에서 가져온다
    """
    found = package_uses(row["이름"])
    assert found, f"{row['이름']} 을 쓰는 곳이 없습니다. 표의 이름을 확인하세요."
    wrong = [(file, module) for file, module in found if module != row["정식_모듈"]]
    assert wrong == [], f"{row['이름']} 은 {row['정식_모듈']} 에서 가져와야 합니다: {wrong}"


@pytest.mark.parametrize(("source", "expected"), [
    ("from homeassistant.core import HomeAssistantError", ["homeassistant.core"]),
    ("from homeassistant.exceptions import HomeAssistantError", ["homeassistant.exceptions"]),
    ("import homeassistant.core as core\nraise core.HomeAssistantError()", ["homeassistant.core"]),
    ("from homeassistant import core\nraise core.HomeAssistantError()", ["homeassistant.core"]),
    ("import homeassistant.core\nraise homeassistant.core.HomeAssistantError()", ["homeassistant.core"]),
    ("from homeassistant.core import *", ["homeassistant.core"]),
    ("from .const import *\nfrom typing import *", []),
    ("from homeassistant.exceptions import ServiceValidationError", []),
], ids=["core 에서 import", "정식 모듈에서 import", "별칭 모듈 속성", "from 으로 가져온 모듈 속성", "전체 경로 속성",
        "HA 모듈 와일드카드", "HA 가 아닌 와일드카드", "다른 이름"])
def test_uses_of_finds_import_and_attribute_access(source, expected):
    """
    [Given] HomeAssistantError 를 여러 방식으로 쓰는 소스
    [When]  쓰는 곳을 찾는다
    [Then]  import 와 모듈 속성 접근 모두 실제 모듈로 찾는다 (검사기가 우회되지 않는지 확인)
    """
    assert uses_of("HomeAssistantError", source) == expected
