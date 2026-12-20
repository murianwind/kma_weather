"""BDD: 통합 항목 고유 ID 에 API 키 원문을 넣지 않는다 — features/entry_unique_id.feature (실제 Home Assistant)"""
import hashlib
from unittest.mock import patch

import pytest
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er
from pytest_bdd import given, parsers, scenarios, then, when
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.kma_weather.const import DOMAIN
from testkit.aio import run_on

scenarios("features/entry_unique_id.feature")

VALIDATION_URL = "https://apis.data.go.kr/1360000/VilageFcstInfoService_2.0/getVilageFcst"


@pytest.fixture(autouse=True)
def no_real_setup():
    """마이그레이션만 확인한다: 실제 통합 설정(네트워크 호출)은 하지 않는다."""
    with patch("custom_components.kma_weather.async_setup_entry", return_value=True), \
            patch("custom_components.kma_weather.async_unload_entry", return_value=True):
        yield


@pytest.fixture
def world():
    return {}


def expected_unique_id(key, prefix):
    return f"{hashlib.sha256(key.encode()).hexdigest()}_{prefix}"


def the_entry(hass, world):
    """시나리오가 다루는 항목: 미리 만든 항목, 없으면 플로우가 만든 항목."""
    return world.get("entry") or world["result"]["result"]


# ── 조건 (Given) ─────────────────────────────────────────────────────────────
@given(parsers.parse('기상청 API 가 결과 코드 "{code}" 을 돌려준다'))
def api_result_code(aioclient_mock, code):
    aioclient_mock.get(VALIDATION_URL, status=200, json={"response": {"header": {"resultCode": code}}})


@given(parsers.parse('API 키 "{key}", 접두어 "{prefix}" 의 이전 버전(1) 항목이 있다'))
def legacy_entry(hass, world, key, prefix):
    entry_with_version(hass, world, key, prefix, 1)


@given(parsers.parse('API 키 "{key}", 접두어 "{prefix}" 의 버전 {version:d} 항목이 있다'))
def entry_with_version(hass, world, key, prefix, version):
    entry = MockConfigEntry(domain=DOMAIN, version=version, title="기상청 날씨: 우리집",
                            data={"api_key": key, "prefix": prefix}, unique_id=f"{key}_{prefix}")
    entry.add_to_hass(hass)
    world["entry"] = entry


@given(parsers.parse('API 키 "{key}", 접두어 "{prefix}" 의 해시 고유 ID 버전 2 항목이 있다'))
def current_entry(hass, world, key, prefix):
    entry = MockConfigEntry(domain=DOMAIN, version=2, data={"api_key": key, "prefix": prefix},
                            unique_id=expected_unique_id(key, prefix))
    entry.add_to_hass(hass)
    world["entry"] = entry


@given(parsers.parse('접두어 "{prefix}" 만 있고 API 키가 없는 이전 버전(1) 항목이 있다'))
def legacy_entry_without_key(hass, world, prefix):
    entry = MockConfigEntry(domain=DOMAIN, version=1, data={"prefix": prefix}, unique_id=f"_{prefix}")
    entry.add_to_hass(hass)
    world["entry"] = entry


@given(parsers.parse('그 항목에 엔티티 "{entity_id}" 와 기기가 등록되어 있다'))
def registered_entity_and_device(hass, world, entity_id):
    entry = world["entry"]
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, entry.entry_id)}, name=entry.title)
    domain, object_id = entity_id.split(".")
    registered = er.async_get(hass).async_get_or_create(
        domain, DOMAIN, f"{entry.entry_id}_temperature", suggested_object_id=object_id,
        config_entry=entry, device_id=device.id)
    world["device_id"], world["entity_id"] = device.id, registered.entity_id


@given("구성요소를 설정한다")
@when("구성요소를 설정한다")
def setup_entry(hass, world):
    async def setup():
        await hass.config_entries.async_setup(world["entry"].entry_id)
        await hass.async_block_till_done()
    run_on(hass, setup())


# ── 만일 (When) ──────────────────────────────────────────────────────────────
@when(parsers.parse('API 키 "{key}", 접두어 "{prefix}" 으로 제출한다'))
def submit(hass, world, key, prefix):
    async def go():
        opened = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
        return await hass.config_entries.flow.async_configure(opened["flow_id"], {"api_key": key, "prefix": prefix})
    world["result"] = run_on(hass, go())


# ── 그러면 (Then) ────────────────────────────────────────────────────────────
@then(parsers.parse('항목의 고유 ID 는 "{key}" 의 SHA-256 해시와 "{prefix}" 으로 만들어진다'))
def unique_id_is_hash(hass, world, key, prefix):
    assert the_entry(hass, world).unique_id == expected_unique_id(key, prefix)


@then(parsers.parse('항목의 고유 ID 에 "{key}" 이 들어 있지 않다'))
def unique_id_has_no_key(hass, world, key):
    assert key not in the_entry(hass, world).unique_id


@then(parsers.parse("항목 버전은 {version:d} 이다"))
def entry_version(world, version):
    assert world["entry"].version == version


@then(parsers.parse('엔티티 "{entity_id}" 와 기기가 그대로 그 항목에 남아 있다'))
def entity_and_device_kept(hass, world, entity_id):
    entry_id = world["entry"].entry_id
    entity = er.async_get(hass).async_get(entity_id)
    device = dr.async_get(hass).async_get(world["device_id"])
    assert entity is not None and entity.config_entry_id == entry_id and entity.device_id == world["device_id"]
    assert device is not None and entry_id in device.config_entries


@then(parsers.parse('"{reason}" 사유로 중단된다'))
def aborted(world, reason):
    assert world["result"]["type"] == FlowResultType.ABORT
    assert world["result"]["reason"] == reason


@then(parsers.parse('"{text}" 오류 로그가 남는다'))
def error_logged(caplog, text):
    assert any(r.levelname == "ERROR" and text in r.getMessage() for r in caplog.records)


@then("항목은 옮기기 실패 상태이다")
def migration_failed(world):
    assert world["entry"].state == ConfigEntryState.MIGRATION_ERROR
