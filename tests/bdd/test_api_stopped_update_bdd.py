"""BDD: 단기·중기예보 미신청(중지)을 감지한 갱신 — features/api_stopped_update.feature"""
from unittest.mock import AsyncMock, MagicMock

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from testkit.aio import run
from testkit.factories import make_coordinator
from testkit.keywords import World

scenarios("features/api_stopped_update.feature")

UNSUB_FLAG = {"단기예보": "_short_unsubscribed", "중기예보": "_mid_unsubscribed"}


@pytest.fixture
def world():
    w = World(saved={})
    w.coord = make_coordinator(location_entity="zone.home")
    for name in ("_approved_store", "_station_store", "_mid_store", "_api_call_store"):
        async def save(data, _name=name):
            w.saved[_name] = data
        setattr(w.coord, name, MagicMock(async_save=save))
    return w


# ── 조건 (Given) ─────────────────────────────────────────────────────────────
@given(parsers.parse('천문 계산 결과로 일출 "{sunrise}", 달 위상 "{phase}"이 준비되어 있다'))
def sun_times_ready(world, sunrise, phase):
    # 천체력이 없는 테스트 환경에서 _calc_sun_times 는 마지막으로 계산해 둔 값을 돌려준다.
    world.coord._sun_times = {"sunrise": sunrise, "moon_phase": phase, "moon_illumination": 100}


@given("승인된 API 는 기상특보뿐이다")
def only_warning_approved(world):
    world.coord.api._approved_apis = {"warning"}


@given(parsers.parse('이번 갱신에서 {api} 미신청이 감지되고 주소 "{address}", 특보 "{warning}"를 받는다'))
@given(parsers.parse('이번 갱신에서 {api} 미신청이 감지되고 주소 "{address}", 특보 "{warning}"을 받는다'))
def unsubscribed_update(world, api, address, warning):
    world.coord.api.fetch_data = AsyncMock(return_value={
        "weather": {"TMP": 25, "address": address, "warning": warning,
                    "forecast_daily": [{"datetime": "2026-12-23T12:00:00+09:00"}]},
        "air": {}, "pollen": None, "raw_forecast": {}, UNSUB_FLAG[api]: True})


# ── 만일 (When) ──────────────────────────────────────────────────────────────
@when("갱신한다")
def refresh(world):
    world.result = run(world.coord._async_update_data())


# ── 그러면 (Then) ────────────────────────────────────────────────────────────
@then(parsers.parse('결과의 주소는 "{address}"이다'))
def result_address(world, address):
    assert world.result["weather"]["address"] == address


@then(parsers.parse('결과의 특보는 "{warning}"이다'))
def result_warning(world, warning):
    assert world.result["weather"]["warning"] == warning


@then(parsers.parse('결과의 일출은 "{sunrise}"이다'))
def result_sunrise(world, sunrise):
    assert world.result["weather"]["sunrise"] == sunrise


@then("결과에 천문 관측 조건과 업데이트 시간이 있다")
def has_observation_and_time(world):
    weather = world.result["weather"]
    assert weather.get("observation_condition")
    assert weather.get("last_updated") is not None


@then("결과에 예보 값(현재온도·일별 예보)은 없다")
def no_forecast_values(world):
    weather = world.result["weather"]
    assert "TMP" not in weather and "forecast_daily" not in weather


@then(parsers.parse('중지 감지 표시는 "{which}"이다'))
def stopped_api(world, which):
    assert world.coord.stopped_api == which


@then("저장된 승인 목록은 기상특보뿐이다")
def saved_approved(world):
    assert world.saved["_approved_store"] == {"approved": ["warning"]}


@then("호출 수를 저장했다")
def saved_calls(world):
    assert "_api_call_store" in world.saved
