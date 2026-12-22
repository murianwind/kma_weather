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


@given(parsers.parse('이번 갱신에서 {api} 미신청이 감지되고 현재 날씨 "{condition}", 풍속 "{wsd}"을 받는다'))
def unsubscribed_with_weather(world, api, condition, wsd):
    world.coord.api.fetch_data = AsyncMock(return_value={
        "weather": {"current_condition": condition, "current_condition_kor": "비", "WSD": wsd,
                    "address": "서울특별시 중구", "warning": "특보없음"},
        "air": {}, "pollen": None, "raw_forecast": {}, UNSUB_FLAG[api]: True})
    world.coord._eval_observation = MagicMock(return_value=("관측불가", {}))


@given(parsers.parse('직전 갱신에서 특보 "{warning}"를 받아 두었다'))
def previous_warning(world, warning):
    world.coord._cached_data = {"weather": {"warning": warning}, "air": {}}


@given(parsers.parse('기상특보 API 승인 상태는 "{state}"이다'))
def warning_approval(world, state):
    if state == "승인":
        world.coord.api._approved_apis.add("warning")
    else:
        world.coord.api._approved_apis.discard("warning")


@given("이번 갱신에서 단기예보 미신청이 감지되고 특보 조회는 실패한다")
def unsubscribed_warning_failed(world):
    world.coord.api.fetch_data = AsyncMock(return_value={
        "weather": {"address": "서울특별시 중구", "warning": None},
        "air": {}, "pollen": None, "raw_forecast": {}, "_short_unsubscribed": True})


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
    assert world.result["weather"].get("warning") == (None if warning == "(없음)" else warning)


@then(parsers.parse('관측 조건 판단에 쓴 현재 날씨는 "{condition}", 풍속은 "{wsd}"이다'))
def observation_inputs(world, condition, wsd):
    used = world.coord._eval_observation.call_args.args[0]
    expected = (None if condition == "(없음)" else condition, None if wsd == "(없음)" else wsd)
    assert (used.get("current_condition"), used.get("WSD")) == expected


@then("결과에 예보 값(현재 날씨·풍속)은 없다")
def no_current_weather(world):
    weather = world.result["weather"]
    assert not {"current_condition", "current_condition_kor", "WSD"} & set(weather)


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
