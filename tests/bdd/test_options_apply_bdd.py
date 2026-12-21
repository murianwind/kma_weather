"""BDD: 옵션 변경 반영 — features/options_apply.feature (실제 Home Assistant, 코루틴은 run_on 으로 실행)"""
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo
from unittest.mock import MagicMock, patch

import pytest
from pytest_bdd import given, parsers, scenarios, then, when
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import CoreState
from homeassistant.exceptions import ConfigEntryNotReady

from custom_components.kma_weather import coordinator as coordinator_module
from custom_components.kma_weather.const import DOMAIN, location_entity
from custom_components.kma_weather.coordinator import KMAWeatherUpdateCoordinator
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


@pytest.fixture(autouse=True)
def recorded_sleep(world):
    """첫 갱신 전 대기(asyncio.sleep)를 기록만 하고 기다리지는 않는다."""
    async def record(seconds, *args):
        if seconds >= 1:   # Home Assistant 내부의 sleep(0) 같은 양보는 빼고 대기만 센다
            world.setdefault("sleeps", []).append(seconds)
    with patch("custom_components.kma_weather.asyncio.sleep", side_effect=record):
        yield


def watch_reloads(hass, world):
    """다시 읽은 횟수: async_setup_entry 로 coordinator 가 새로 등록될 때마다 센다."""
    world["coordinators"] = [hass.data[DOMAIN][world["entry"].entry_id]]


# ── 조건 (Given) ─────────────────────────────────────────────────────────────
@given(parsers.parse('위치 엔티티가 "{entity}" 이고 접두어가 "{prefix}" 인 통합구성요소가 설정되어 있다'))
@when(parsers.parse('위치 엔티티가 "{entity}" 이고 접두어가 "{prefix}" 인 통합구성요소를 설정한다'))
def integration(hass, kma_api_mock_factory, world, entity, prefix):
    kma_api_mock_factory("full_test")
    entry = MockConfigEntry(domain=DOMAIN, version=2, entry_id=f"options_{prefix}",
                            data={"api_key": "k", "prefix": prefix, "location_entity": entity})
    entry.add_to_hass(hass)
    settle(hass, hass.config_entries.async_setup(entry.entry_id))
    world["entry"], world["first_coordinator"] = entry, hass.data[DOMAIN][entry.entry_id]
    world["setup_sleeps"], world["sleeps"] = list(world.get("sleeps", [])), []
    watch_reloads(hass, world)


@given("Home Assistant 가 시작하는 중이다")
def hass_starting(hass):
    hass.set_state(CoreState.starting)


@given(parsers.parse('"{entity}" 위치에 오늘 최저 {low:d}도, 최고 {high:d}도가 저장되어 있다'))
def stored_daily_temps(hass_storage, entity, low, high):
    key = f"{DOMAIN}_{entity.replace('.', '_')}_daily_temp"
    today = datetime.now(ZoneInfo("Asia/Seoul")).strftime("%Y%m%d")
    hass_storage[key] = {"version": 1, "key": key, "data": {"date": today, "min": low, "max": high}}


@given("다음 첫 갱신은 한 번 실패한다")
def first_refresh_fails_once(world, monkeypatch):
    original = KMAWeatherUpdateCoordinator.async_config_entry_first_refresh
    calls = {"n": 0}

    async def flaky(self):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ConfigEntryNotReady("테스트: 첫 갱신 실패")
        return await original(self)

    monkeypatch.setattr(KMAWeatherUpdateCoordinator, "async_config_entry_first_refresh", flaky)


@given(parsers.parse('옵션에서 pause_zones 를 "{zone}" 로 저장했다'))
def saved_pause_zones(hass, world, zone):
    save_pause_zones(hass, world, zone)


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
        # 코디네이터가 항목을 해제할 때 멈추도록 등록한다(DataUpdateCoordinator의 config_entry 처리)
        async_on_unload=lambda _func: None,
    )


# ── 만일 (When) ──────────────────────────────────────────────────────────────
def save_options(hass, world, user_input):
    async def go():
        opened = await hass.config_entries.options.async_init(world["entry"].entry_id)
        return await hass.config_entries.options.async_configure(opened["flow_id"], user_input)
    settle(hass, go())
    world["coordinators"].append(hass.data[DOMAIN].get(world["entry"].entry_id))


@when("다시 시도한다")
def retry(hass, world):
    settle(hass, hass.config_entries.async_reload(world["entry"].entry_id))


@when("코디네이터를 만든다")
def build_coordinator(world):
    world["entry"].entry_id = "options_unit"
    world["entry"].data["api_key"] = "k"
    with patch.object(coordinator_module, "async_get_clientsession", return_value=MagicMock()):
        world["coordinator"] = KMAWeatherUpdateCoordinator(MagicMock(), world["entry"])


@when(parsers.parse('옵션에서 위치 엔티티를 "{entity}" 으로 저장한다'))
def save_location(hass, world, entity):
    save_options(hass, world, {"location_entity": entity})


@when(parsers.parse('옵션에서 pause_zones 를 "{zone}" 로 저장한다'))
def save_pause_zones(hass, world, zone):
    save_options(hass, world, {"location_entity": location_entity(world["entry"]), "pause_zones": [zone]})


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


@then(parsers.parse('업데이트 버튼 "{entity_id}" 가 없다'))
def button_missing(hass, entity_id):
    state = hass.states.get(entity_id)   # 등록부에 남은 엔티티는 "사용할 수 없음"으로 남는다
    assert state is None or state.state == STATE_UNAVAILABLE


@then("코디네이터는 pause_zones 를 적용하지 않는다")
def pause_zones_not_applied(hass, world):
    coordinator = hass.data[DOMAIN][world["entry"].entry_id]
    assert not coordinator._pause_zones_apply()
    assert coordinator._unsub_location is None


@then(parsers.parse("통합 항목을 {count:d}번 다시 읽었다"))
def reloaded_times(world, count):
    distinct = {id(c) for c in world["coordinators"]}
    assert len(world["coordinators"]) == count + 1 and len(distinct) == count + 1


def daily_temps(hass, world):
    coordinator = hass.data[DOMAIN][world["entry"].entry_id]
    return coordinator._daily_min_temp, coordinator._daily_max_temp


@then("코디네이터의 오늘 최저·최고 기온은 저장값이 아니다")
def temps_not_restored(hass, world):
    low, high = daily_temps(hass, world)
    assert low != -30 and high != 50


@then(parsers.parse("코디네이터의 오늘 최저·최고 기온은 {low:d}도, {high:d}도이다"))
def temps_restored(hass, world, low, high):
    assert daily_temps(hass, world) == (low, high)


@then("항목은 다시 시도를 기다린다")
def setup_retry(world):
    assert world["entry"].state is ConfigEntryState.SETUP_RETRY


@then(parsers.parse("옵션 변경 감지는 {count:d}개이다"))
def update_listeners(world, count):
    assert len(world["entry"].update_listeners) == count


@then("다시 읽을 때 첫 갱신 전에 기다리지 않았다")
def no_wait_on_reload(world):
    assert world["sleeps"] == []


@then("첫 갱신 전에 10~30초 기다렸다")
def waited_on_startup(world):
    assert len(world["setup_sleeps"]) == 1 and 10 <= world["setup_sleeps"][0] <= 30


@then(parsers.parse('일 기온·중기예보·측정소 저장본 키는 "{base}" 기준이다'))
def location_store_keys(world, base):
    coordinator = world["coordinator"]
    assert [coordinator._store.key, coordinator._mid_store.key, coordinator._station_store.key] == [
        f"{DOMAIN}_{base}_daily_temp", f"{DOMAIN}_{base}_mid_cache", f"{DOMAIN}_{base}_station_cache"]


@then(parsers.parse('승인 API 저장본 키는 "{base}" 기준이다'))
def approved_store_key(world, base):
    assert world["coordinator"]._approved_store.key == f"{DOMAIN}_{base}_approved_apis"


@then(parsers.parse('쓰는 위치 엔티티는 "{expected}" 이다'))
def used_location(world, expected):
    assert location_entity(world["entry"]) == TOKENS.get(expected, expected)
