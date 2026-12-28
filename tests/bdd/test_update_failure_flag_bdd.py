"""BDD: 갱신 실패 표시 — features/update_failure_flag.feature"""
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from custom_components.kma_weather.sensor import KMACustomSensor
from testkit.aio import run
from testkit.factories import make_coordinator, zone_state
from testkit.keywords import World

scenarios("features/update_failure_flag.feature")

HOME = (37.56, 126.98)
SUCCESS = {"weather": {"TMP": 25}, "air": {}, "pollen": None, "raw_forecast": {}}


def at(hhmm: str, coord) -> datetime:
    """오늘 hh:mm (코디네이터 시간대)."""
    hour, minute = map(int, hhmm.split(":"))
    return datetime(2026, 12, 15, hour, minute, tzinfo=coord.api.tz)


def expected_time(text: str, coord):
    return None if text == "없음" else at(text, coord)


@pytest.fixture
def world():
    w = World()
    # pause_zones 존을 쓸 수 있도록 기기를 device_tracker 로 두고 존은 집(반경 100m)으로 둔다.
    w.coord = make_coordinator(
        zones={"zone.home": zone_state("zone.home", *HOME, radius=100)},
        location_entity="device_tracker.phone", pause_zones=["zone.home"], location=(37.0, 127.5))
    w.coord.api.fetch_data = AsyncMock(return_value=dict(SUCCESS))
    return w


# ── 조건 (Given) ─────────────────────────────────────────────────────────────
@given(parsers.parse('직전 갱신 상태는 "{state}"이다'))
def previous_state(world, state):
    if state.startswith("실패 중"):
        world.coord.update_failed = True
        world.coord.last_update_failed_at = at(state.split("(")[1].rstrip(")"), world.coord)


@given(parsers.parse('이번 갱신에서는 "{outcome}"'))
def this_outcome(world, outcome):
    coord = world.coord
    if outcome == "빈 응답을 받는다":
        coord.api.fetch_data = AsyncMock(return_value=None)
    elif outcome == "오류가 난다":
        coord.api.fetch_data = AsyncMock(side_effect=RuntimeError("boom"))
    elif outcome == "위치를 알 수 없다":
        coord._resolve_location = MagicMock(return_value=(None, None))
    elif outcome == "pause_zones 존 안이다":
        coord._resolve_location = MagicMock(return_value=HOME)
    elif outcome == "단기예보를 받지 못한다":
        coord.api.fetch_data = AsyncMock(return_value={
            "weather": {"TMP": 30, "last_updated": "새 시각"}, "air": {}, "pollen": None,
            "raw_forecast": {}, "_short_failed": True})
    elif outcome == "미신청 응답을 받는다":
        coord.api.fetch_data = AsyncMock(return_value={**SUCCESS, "_short_unsubscribed": True})
    elif outcome == "중기예보는 미신청이고 단기예보를 받지 못한다":
        coord.api.fetch_data = AsyncMock(return_value={
            "weather": {"TMP": None}, "air": {}, "pollen": None, "raw_forecast": {},
            "_mid_unsubscribed": True, "_short_failed": True})
    else:
        assert outcome == "성공한다"


@given(parsers.parse('이번 갱신에서는 단기예보는 받지 못하고 특보는 "{warning}"를 받는다'))
def short_failed_with_warning(world, warning):
    world.coord.api.fetch_data = AsyncMock(return_value={
        "weather": {"TMP": 30, "warning": warning}, "air": {}, "pollen": None,
        "raw_forecast": {}, "_short_failed": True})


@given(parsers.parse('직전 갱신에서 특보 "{warning}"를 받아 두었다'))
def previous_warning(world, warning):
    world.coord._cached_data = {"weather": {"TMP": 25, "warning": warning}, "air": {}}


@given("그 특보는 다른 특보구역의 것이다")
def warning_from_other_area(world):
    world.coord._cached_data["weather"]["warning_area_code"] = "L0000000"


@given("이번 갱신에서는 단기예보 미신청이고 특보는 받지 못한다")
def unsubscribed_and_warning_failed(world):
    world.coord.api.fetch_data = AsyncMock(return_value={
        "weather": {"warning": None}, "air": {}, "pollen": None,
        "raw_forecast": {}, "_short_unsubscribed": True})


@given(parsers.parse('기상특보 API 승인 상태는 "{state}"이다'))
def warning_approval(world, state):
    if state == "승인":
        world.coord.api._approved_apis.add("warning")
    else:
        world.coord.api._approved_apis.discard("warning")


@given("이번 갱신에서는 단기예보와 특보를 모두 받지 못한다")
@when("이번 갱신에서는 단기예보와 특보를 모두 받지 못한다")
def short_and_warning_failed(world):
    world.coord.api.fetch_data = AsyncMock(return_value={
        "weather": {"TMP": None, "warning": None}, "air": {}, "pollen": None,
        "raw_forecast": {}, "_short_failed": True})


@given("이번 갱신에서는 단기예보는 성공하고 특보는 받지 못한다")
def warning_failed_only(world):
    world.coord.api.fetch_data = AsyncMock(side_effect=lambda **_: {
        "weather": {"TMP": 30, "warning": None}, "air": {}, "pollen": None, "raw_forecast": {}})


@given("아직 받아 둔 데이터가 없다")
def no_cached_data(world):
    world.coord._cached_data = None


@given("저장소에 쓸 때마다 오류가 난다")
def stores_fail(world):
    for name in ("_approved_store", "_station_store", "_mid_store", "_api_call_store"):
        store = MagicMock()
        store.async_save = AsyncMock(side_effect=OSError("disk full"))
        setattr(world.coord, name, store)
    # 측정소·중기예보는 받아 둔 값이 있을 때만 쓰므로, 저장 시도가 일어나도록 값을 채운다.
    world.coord.api._cached_station = "중구"
    world.coord.api._cache_mid_tm_fc_dt = at("06:00", world.coord)
    world.coord._mid_saved_tm_fc = None


@given("갱신이 성공해 기온 25를 받아 두었다")
def succeeded_once(world):
    world.coord._now = MagicMock(return_value=at("09:00", world.coord))
    world.success = run(world.coord._async_update_data())
    world.success_last_updated = world.success["weather"]["last_updated"]


@given(parsers.parse('갱신 실패 표시가 "{flag}"이고 마지막 실패 시각은 "{failed_at}"이다'))
def failure_state(world, flag, failed_at):
    world.coord.data = {"weather": {}, "air": {}}
    world.coord.update_failed = flag == "켜짐"
    world.coord.last_update_failed_at = expected_time(failed_at, world.coord)


@given("코디네이터에 데이터가 없다")
def no_data(world):
    world.coord.data = None


# ── 만일 (When) ──────────────────────────────────────────────────────────────
@when(parsers.parse('"{hhmm}"에 갱신한다'))
def refresh(world, hhmm):
    world.coord._now = MagicMock(return_value=at(hhmm, world.coord))
    world.result = run(world.coord._async_update_data())


# ── 그러면 (Then) ────────────────────────────────────────────────────────────
@then(parsers.parse('갱신 실패 표시는 "{flag}"이다'))
def failure_flag(world, flag):
    assert world.coord.update_failed is (flag == "켜짐")


@then(parsers.parse('마지막 실패 시각은 "{failed_at}"이다'))
def failure_time(world, failed_at):
    assert world.coord.last_update_failed_at == expected_time(failed_at, world.coord)


@then(parsers.parse("결과의 기온은 {temp:d}이다"))
def result_temperature(world, temp):
    assert world.result["weather"]["TMP"] == temp


@then(parsers.parse('결과의 특보는 "{warning}"이다'))
def result_warning(world, warning):
    assert world.result["weather"].get("warning") == (None if warning == "(없음)" else warning)


@then(parsers.parse('중지된 API 는 "{name}"이다'))
def stopped_api(world, name):
    assert world.coord.stopped_api == name


@then("저장소마다 쓰기를 시도했다")
def every_store_tried(world):
    for name in ("_approved_store", "_station_store", "_mid_store", "_api_call_store"):
        assert getattr(world.coord, name).async_save.await_count >= 1, name


@then("결과의 업데이트 시간은 마지막 성공 때 그대로다")
def last_updated_unchanged(world):
    assert world.result["weather"]["last_updated"] == world.success_last_updated


@then(parsers.parse('"업데이트 시간" 센서 속성 "{name}"는 "{value}"이다'))
@then(parsers.parse('"업데이트 시간" 센서 속성 "{name}"은 "{value}"이다'))
def sensor_attribute(world, name, value):
    sensor = KMACustomSensor(world.coord, "last_updated", "kma", MagicMock())
    attrs = sensor.extra_state_attributes
    if name == "갱신_실패":
        assert attrs[name] is (value == "true")
    else:
        assert attrs[name] == expected_time(value, world.coord)
