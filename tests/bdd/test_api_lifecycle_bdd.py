"""BDD: API 중지·재개에 따른 업데이트 동작 — features/api_lifecycle.feature"""
import copy
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from pytest_bdd import given, parsers, scenarios, then, when

from custom_components.kma_weather import area_codes as area_codes_module
from custom_components.kma_weather.sensor import KMACustomSensor
from testkit.aio import run
from testkit.factories import kst, make_coordinator
from testkit.keywords import World

scenarios("features/api_lifecycle.feature")


@pytest.fixture
def world():
    area_codes_module.load_area_data()  # 구역코드 표 (정적 데이터)
    return World()


def stopped_payload(flag):
    return {"weather": {}, "air": {}, "pollen": None, "raw_forecast": {}, flag: True}


# ── 조건 (Given) ─────────────────────────────────────────────────────────────
@given("기기가 있고 단기예보와 중기예보가 승인된 상태이다")
def device_approved(world):
    world.coord = make_coordinator(location_entity="zone.home", location=(37.5, 127.0))
    world.coord.api._approved_apis, world.coord.api._pending_apis = {"short", "mid"}, set()


@given("기기가 있고 단기예보와 중기예보가 신청 대기 상태이다")
def device_pending(world):
    world.coord = make_coordinator(location_entity="zone.home", location=(37.5, 127.0))
    world.coord.api._approved_apis, world.coord.api._pending_apis = set(), {"short", "mid"}
    world.coord._cached_data = {"weather": {}, "air": {}, "pollen": None}


@given("이전에 받은 기온 20도 데이터가 캐시되어 있다")
def cached_data(world):
    world.coord._cached_data = {"weather": {"TMP": 20}, "air": {}, "pollen": None}
    world.coord.api._cache_forecast_map = {"20260411": {"1000": {"TMP": "20"}}}
    world.coord.api._cache_mid_ta, world.coord.api._cache_mid_land = {"taMax5": "14"}, {"wf5Am": "맑음"}
    world.coord.api._cache_mid_tm_fc_dt = kst(2026, 4, 10, 18)
    world.coord._mid_store.async_save = AsyncMock()


PREV_AIR, PREV_POLLEN, PREV_UV = {"pm10Value": 30}, {"worst": "낮음"}, {"uv_value": 3}
PREV_CACHES = {
    "대기질·꽃가루·자외선 있음": {"weather": {"TMP": 20}, "air": PREV_AIR, "pollen": PREV_POLLEN, "uv": PREV_UV},
    "대기질만 있음": {"weather": {"TMP": 20}, "air": PREV_AIR},
    "꽃가루만 있음": {"weather": {"TMP": 20}, "pollen": PREV_POLLEN},
    "없음": None,
}
EXPECTED_RESULTS = {
    "예보 값 없음, air·pollen·uv 직전 값": {"weather": {}, "air": PREV_AIR, "pollen": PREV_POLLEN, "uv": PREV_UV},
    "예보 값 없음, air 직전 값, pollen·uv 없음": {"weather": {}, "air": PREV_AIR, "pollen": None, "uv": None},
    "예보 값 없음, air 빈 값, pollen 직전 값, uv 없음": {"weather": {}, "air": {}, "pollen": PREV_POLLEN, "uv": None},
    "예보 값 없음, air 빈 값, pollen·uv 없음": {"weather": {}, "air": {}, "pollen": None, "uv": None},
}


@given(parsers.parse('이전 캐시는 "{cache}"이다'))
def previous_cache(world, cache):
    # 코드가 캐시 사전을 고쳐도 기대값이 따라 바뀌지 않도록 사본을 넣는다.
    world.coord._cached_data = copy.deepcopy(PREV_CACHES[cache])
    world.coord._mid_store.async_save = AsyncMock()


@given(parsers.parse("이번 업데이트에서 {api} 가 미신청으로 판정된다"))
def api_unsubscribed(world, api):
    flag = {"단기예보": "_short_unsubscribed", "중기예보": "_mid_unsubscribed"}[api]
    world.coord.api.fetch_data = AsyncMock(return_value=stopped_payload(flag))


@given(parsers.parse("이번 업데이트에서 API 가 기온 {temp:d}도 정상 응답을 준다"))
def api_ok(world, temp):
    world.coord.api.fetch_data = AsyncMock(return_value={
        "weather": {"TMP": temp, "current_condition": "sunny"}, "air": {}, "pollen": {}, "raw_forecast": {}})


@given(parsers.parse('중지된 API 로 "{name}"가 기록되어 있다'))
def stopped_recorded(world, name):
    coord = MagicMock()
    coord.data = {"weather": {}, "air": {}, "pollen": None}
    coord.api._approved_apis = set()
    coord._shared_counts = {"단기예보": 5, "중기예보": 3, "에어코리아_측정소": 2, "에어코리아_대기": 2,
                            "기상특보": 2, "꽃가루": 1, "date": "20260428",
                            "last_reason": "자동 업데이트"}
    coord.api_call_total = MagicMock(return_value=15)
    coord.stopped_api = name
    world.sensor_coordinator = coord


@given("중지된 API 기록이 없다")
def no_stopped_recorded(world):
    stopped_recorded(world, "단기예보")
    world.sensor_coordinator.stopped_api = None


@given(parsers.parse("오늘 단기예보 {short:d}회와 중기예보 {mid:d}회 호출이 집계되어 있다"))
def counted_today(world, short, mid):
    shared = world.coord._shared_counts
    shared["단기예보"], shared["중기예보"] = short, mid


@given("이번 업데이트에서 API 가 응답하지 않는다")
def api_no_response(world):
    world.coord.api.fetch_data = AsyncMock(return_value=None)


@given(parsers.parse('중지된 API 로 "{name}"가 감지된 적이 있다'))
def stopped_detected_before(world, name):
    world.coord.stopped_api = name


# ── 만일 (When) ──────────────────────────────────────────────────────────────
@when("업데이트가 실행된다")
def update(world):
    world.result = run(world.coord._async_update_data())


@when("API 호출 횟수 센서의 속성을 읽는다")
def read_attributes(world):
    with patch.object(CoordinatorEntity, "available", new_callable=lambda: property(lambda self: True)):
        sensor = KMACustomSensor(world.sensor_coordinator, "api_calls_today", "kma", MagicMock())
        world.attrs = sensor.extra_state_attributes


# ── 그러면 (Then) ────────────────────────────────────────────────────────────
@then("예보 캐시는 비워진다")
def forecast_cache_cleared(world):
    assert world.coord.api._cache_forecast_map == {}


@then("중기예보 캐시와 저장본도 비워진다")
def mid_cache_cleared(world):
    api = world.coord.api
    assert (api._cache_mid_ta, api._cache_mid_land, api._cache_mid_tm_fc_dt) == ({}, {}, None)
    world.coord._mid_store.async_save.assert_called_once_with({})


FORECAST_KEYS = ("TMP", "forecast_daily", "forecast_twice_daily", "forecast_hourly", "TMX_today", "TMN_today")


def assert_no_forecast(data):
    weather = data.get("weather", {})
    assert not [key for key in FORECAST_KEYS if key in weather]


@then("센서 데이터에 예보 값은 없다")
def weather_has_no_forecast(world):
    assert_no_forecast(world.result)


@then(parsers.parse('센서 데이터는 "{expected}"이다'))
def result_matches(world, expected):
    assert_no_forecast(world.result)
    assert {k: v for k, v in world.result.items() if k != "weather"} == {
        k: v for k, v in EXPECTED_RESULTS[expected].items() if k != "weather"}


@then(parsers.parse('저장된 캐시도 "{expected}"이다'))
def cache_matches_expected(world, expected):
    result_matches(World(result=world.coord._cached_data), expected)


@then(parsers.parse('중지된 API 로 "{name}"가 기록된다'))
def stopped_recorded_then(world, name):
    assert world.coord.stopped_api == name
    assert "api_중지" not in world.coord._shared_counts   # 호출 수 사전에는 섞지 않는다


@then("중지된 API 기록은 없다")
def no_stopped_then(world):
    assert world.coord.stopped_api is None


@then(parsers.parse("API 호출 횟수 합계는 {total:d}이다"))
def call_total(world, total):
    assert world.coord.api_call_total() == total


@then(parsers.parse("센서 데이터의 기온은 {temp:d}도이다"))
def temperature(world, temp):
    assert world.result["weather"]["TMP"] == temp


@then(parsers.parse('"API_중지_감지" 속성에 "{name}"가 들어 있다'))
def stopped_attribute(world, name):
    assert name in world.attrs["API_중지_감지"]


@then('"API_중지_감지" 속성은 없다')
def no_stopped_attribute(world):
    assert "API_중지_감지" not in world.attrs


@then("갱신 실패로 표시된다")
def update_failed(world):
    assert world.coord.update_failed is True
