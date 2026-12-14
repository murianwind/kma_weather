"""BDD: 첫 갱신 실패 시 데이터 형태 — features/first_update_failure.feature"""
from unittest.mock import AsyncMock, MagicMock

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from custom_components.kma_weather import area_codes as area_codes_module
from custom_components.kma_weather.sensor import KMACustomSensor
from testkit.aio import run
from testkit.factories import make_coordinator, zone_state
from testkit.keywords import World

scenarios("features/first_update_failure.feature")

CACHED = {"weather": {"TMP": 20}, "air": {}}
HOME = (37.56, 126.98)


@pytest.fixture
def world():
    area_codes_module.load_area_data()
    return World()


@given("아직 받아 둔 데이터가 없는 통합구성요소가 있다")
def no_data(world):
    world.cached = None
    world.coord = make_coordinator(location_entity="zone.home", location=(37.5, 127.0))
    world.coord._cached_data = None


@given("이미 받아 둔 데이터가 있는 통합구성요소가 있다")
def has_data(world):
    world.cached = CACHED
    world.coord = make_coordinator(location_entity="zone.home", location=(37.5, 127.0))
    world.coord._cached_data = CACHED


@given("기기가 pause_zones 존 안에 있다")
def inside_pause_zone(world):
    world.coord = make_coordinator(
        zones={"zone.home": zone_state("zone.home", *HOME, radius=100)},
        location_entity="device_tracker.phone", pause_zones=["zone.home"], location=HOME)
    # 직전에 정한 캐시 상태를 유지한다 (없는 상태/있는 상태 조건이 먼저 올 수 있음)
    world.coord._cached_data = world.cached


@given("기상청이 빈 응답을 돌려준다")
def empty_response(world):
    world.coord.api.fetch_data = AsyncMock(return_value=None)


@given("기상청 호출 중 오류가 난다")
def api_error(world):
    world.coord.api.fetch_data = AsyncMock(side_effect=RuntimeError("boom"))


@when("갱신한다")
def refresh(world):
    world.result = run(world.coord._async_update_data())


@then("결과는 빈 기본 구조이다")
def empty_structure(world):
    assert world.result == {"weather": {}, "air": {}}


@then("결과는 받아 둔 데이터 그대로이다")
def same_cached(world):
    assert world.result is CACHED


@then("기상청은 호출되지 않았다")
def api_not_called(world):
    assert world.coord.api.fetch_data.await_count == 0


@then(parsers.parse('"{sensor_type}" 센서의 값은 없다'))
def sensor_value_empty(world, sensor_type):
    world.coord.data = world.result
    sensor = KMACustomSensor(world.coord, sensor_type, "kma", MagicMock())
    assert sensor.native_value is None
