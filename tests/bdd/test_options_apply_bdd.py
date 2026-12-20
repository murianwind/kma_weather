"""BDD: 옵션 변경 반영 — features/options_apply.feature (실제 Home Assistant, 코루틴은 run_on 으로 실행)"""
from types import SimpleNamespace

import pytest
from pytest_bdd import given, parsers, scenarios, then, when
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.kma_weather.const import DOMAIN, location_entity
from testkit.aio import run_on

scenarios("features/options_apply.feature")

TOKENS = {"(없음)": None, "(빈칸)": ""}


@pytest.fixture
def world():
    return {}


def settle(hass, coroutine):
    async def go():
        result = await coroutine
        await hass.async_block_till_done()
        return result
    return run_on(hass, go())


# ── 조건 (Given) ─────────────────────────────────────────────────────────────
@given(parsers.parse('위치 엔티티가 "{entity}" 이고 접두어가 "{prefix}" 인 통합구성요소가 설정되어 있다'))
def integration(hass, kma_api_mock_factory, world, entity, prefix):
    kma_api_mock_factory("full_test")
    entry = MockConfigEntry(domain=DOMAIN, version=2, entry_id=f"options_{prefix}",
                            data={"api_key": "k", "prefix": prefix, "location_entity": entity})
    entry.add_to_hass(hass)
    settle(hass, hass.config_entries.async_setup(entry.entry_id))
    world["entry"], world["first_coordinator"] = entry, hass.data[DOMAIN][entry.entry_id]


@given(parsers.parse('"{entity}" 이 위도 {lat:f}, 경도 {lon:f} 에 있다'))
def entity_at(hass, entity, lat, lon):
    hass.states.async_set(entity, "not_home", {"latitude": lat, "longitude": lon})


@given(parsers.parse('존 "{zone}" 가 있다'))
def zone_exists(hass, zone):
    hass.states.async_set(zone, "0", {"latitude": 37.5, "longitude": 127.0, "radius": 100, "friendly_name": "회사"})


@given(parsers.parse('처음 설정한 위치 엔티티는 "{data}" 이고 옵션의 위치 엔티티는 "{options}" 이다'))
def entry_values(world, data, options):
    data_value, options_value = TOKENS.get(data, data), TOKENS.get(options, options)
    world["entry"] = SimpleNamespace(
        data={} if data_value is None else {"location_entity": data_value},
        options={} if options_value is None else {"location_entity": options_value},
    )


# ── 만일 (When) ──────────────────────────────────────────────────────────────
def save_options(hass, world, user_input):
    async def go():
        opened = await hass.config_entries.options.async_init(world["entry"].entry_id)
        return await hass.config_entries.options.async_configure(opened["flow_id"], user_input)
    settle(hass, go())


@when(parsers.parse('옵션에서 위치 엔티티를 "{entity}" 으로 저장한다'))
def save_location(hass, world, entity):
    save_options(hass, world, {"location_entity": entity})


@when(parsers.parse('옵션에서 pause_zones 를 "{zone}" 로 저장한다'))
def save_pause_zones(hass, world, zone):
    save_options(hass, world, {"location_entity": world["entry"].data["location_entity"], "pause_zones": [zone]})


# ── 그러면 (Then) ────────────────────────────────────────────────────────────
@then("통합 항목을 다시 읽었다")
def reloaded(hass, world):
    current = hass.data[DOMAIN][world["entry"].entry_id]
    assert current is not world["first_coordinator"]


@then(parsers.parse("코디네이터가 찾은 위치는 위도 {lat:f}, 경도 {lon:f} 이다"))
def resolved_location(hass, world, lat, lon):
    assert hass.data[DOMAIN][world["entry"].entry_id]._resolve_location() == (lat, lon)


@then(parsers.parse('업데이트 버튼 "{entity_id}" 가 만들어진다'))
def button_created(hass, entity_id):
    assert hass.states.get(entity_id) is not None


@then("코디네이터는 pause_zones 를 적용한다")
def pause_zones_applied(hass, world):
    coordinator = hass.data[DOMAIN][world["entry"].entry_id]
    assert coordinator._pause_zones_apply()
    assert coordinator._unsub_location is not None   # 위치 변화 구독도 시작했다


@then(parsers.parse('쓰는 위치 엔티티는 "{expected}" 이다'))
def used_location(world, expected):
    assert location_entity(world["entry"]) == TOKENS.get(expected, expected)
