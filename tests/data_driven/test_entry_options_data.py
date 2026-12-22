"""데이터 드리븐: 설정·옵션 화면 번역과 엔티티 ID 접두어.

  translation_keys.csv  번역 파일에 꼭 있어야 하는 키
  entity_prefix.csv     접두어 → 세 플랫폼(센서·버튼·날씨)의 엔티티 ID 접두어
"""
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from custom_components.kma_weather import sensor as sensor_module
from custom_components.kma_weather.button import KMAUpdateButton
from custom_components.kma_weather.const import API_SERVICES, DOMAIN, entity_prefix
from custom_components.kma_weather.weather import KMAWeather
from testkit.aio import run
from testkit.factories import make_coordinator
from testkit.tables import read_csv, table_params

COMPONENT = Path(__file__).resolve().parents[2] / "custom_components" / "kma_weather"
STRINGS = json.loads((COMPONENT / "strings.json").read_text(encoding="utf-8"))
KO = json.loads((COMPONENT / "translations" / "ko.json").read_text(encoding="utf-8"))


def lookup(tree: dict, path: str):
    for part in path.split("."):
        tree = tree[part]
    return tree


# ── 번역 파일 ────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("row", table_params(read_csv("translation_keys.csv"), lambda r: r["경로"]))
@pytest.mark.parametrize("name, tree", [("strings.json", STRINGS), ("ko.json", KO)])
def test_translation_has_key(row, name, tree):
    """[Then] 번역 파일에 화면 라벨·오류·중단 문구가 있다 (옵션은 최상위 options 아래)."""
    assert lookup(tree, row["경로"]), f"{name}: {row['경로']}"


def test_options_are_not_nested_under_config():
    """[Then] 옵션 번역은 config 아래가 아니라 최상위에 있다 (config 아래면 Home Assistant 가 읽지 않는다)."""
    assert "options" not in STRINGS["config"]
    assert "options" not in KO["config"]


def test_ko_translation_matches_strings():
    """[Then] 한국어 번역은 strings.json 과 같다 (한쪽만 고쳐 어긋나는 것을 막는다)."""
    assert KO == STRINGS


@pytest.mark.parametrize("key", sorted(API_SERVICES))
def test_setup_description_lists_every_api(key):
    """[Then] 설정 화면 안내에 통합이 쓰는 모든 API 의 신청 주소가 있고, 개수도 맞다."""
    description = STRINGS["config"]["step"]["user"]["description"]
    assert API_SERVICES[key][1] in description
    assert f"아래 {len(API_SERVICES)}개 항목" in description


# ── 엔티티 ID 접두어 ─────────────────────────────────────────────────────────
def make_entry(prefix):
    entry = MagicMock()
    entry.entry_id, entry.title = "prefix_test", "기상청 날씨: 우리집"
    entry.data = {"api_key": "key", "prefix": prefix, "location_entity": "device_tracker.phone"}
    entry.options = {}
    return entry


def sensor_entity_ids(coord, entry):
    added = []
    coord.hass.data[DOMAIN] = {entry.entry_id: coord}
    run(sensor_module.async_setup_entry(coord.hass, entry, added.extend))
    return [e.entity_id for e in added]


@pytest.mark.parametrize("row", table_params(read_csv("entity_prefix.csv"), lambda r: r["분류"]))
def test_every_platform_uses_the_same_entity_prefix(row):
    """
    [Given] 통합 항목의 접두어(예전 항목의 대문자·공백·한글 포함)
    [When]  센서·버튼·날씨 엔티티를 만든다
    [Then]  세 플랫폼 모두 같은 접두어(slugify)로 올바른 엔티티 ID 를 만든다
    """
    entry = make_entry(row["접두어"])
    coord = make_coordinator()
    expected = row["기대_접두어"]

    assert entity_prefix(entry) == expected
    assert all(eid.startswith(f"sensor.{expected}_") for eid in sensor_entity_ids(coord, entry))
    assert KMAUpdateButton(coord, entry).entity_id == f"button.{expected}_manual_update"
    assert KMAWeather(coord, entry).entity_id == f"weather.{expected}_weather"
