"""BDD: 주소(역지오코딩) 조회 캐시 — features/address_cache.feature"""
from unittest.mock import AsyncMock

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from custom_components.kma_weather import api_kma
from testkit.aio import run
from testkit.forecasts import make_api
from testkit.keywords import World

scenarios("features/address_cache.feature")


@pytest.fixture
def world(monkeypatch):
    clock = {"now": 1000.0}
    monkeypatch.setattr(api_kma, "_monotonic", lambda: clock["now"])
    api = make_api()
    api._fetch = AsyncMock(return_value=None)
    return World(api=api, clock=clock)


# ── 조건 (Given) ─────────────────────────────────────────────────────────────
@given(parsers.parse('Nominatim 이 "{address}"를 알려 준다'))
def nominatim_answers(world, address):
    city, district = (address.split() + [""])[:2]
    world.api._fetch.return_value = {"address": {"city": city, "borough": district}}


@given(parsers.parse('Nominatim 이 시/도 "{province}", 시 "{city}"를 알려 준다'))
def nominatim_answers_province(world, province, city):
    parts = {"city": city, "borough": "봉담읍"}
    if province != "(없음)":
        parts["province"] = province
    world.api._fetch.return_value = {"address": parts}
    world.api._discover_airkorea_station_code = AsyncMock(return_value=None)


@given("Nominatim 이 주소 성분이 빈 응답을 준다")
def nominatim_empty_address(world):
    world.api._fetch.return_value = {"address": {}}


@given("Nominatim 이 응답하지 않는다")
def nominatim_down(world):
    world.api._fetch.return_value = None


@given("측정소코드는 구할 수 없다")
def station_code_unavailable(world):
    world.api._discover_airkorea_station_code = AsyncMock(return_value=None)


# ── 만일 (When) ──────────────────────────────────────────────────────────────
@when(parsers.parse("위도 {lat:f}, 경도 {lon:f} 의 주소를 {count:d}번 묻는다"))
def ask_repeatedly(world, lat, lon, count):
    for _ in range(count):
        world.address = run(world.api._get_address(lat, lon))


@when(parsers.parse("위도 {lat:f}, 경도 {lon:f} 의 주소를 묻는다"))
def ask_once(world, lat, lon):
    world.address = run(world.api._get_address(lat, lon))
    world.last_position = (lat, lon)


@when(parsers.parse("{seconds:d}초 뒤에 같은 좌표의 주소를 다시 묻는다"))
def ask_again_later(world, seconds):
    world.clock["now"] += seconds
    world.address = run(world.api._get_address(*world.last_position))


@when(parsers.parse("위도 {lat:f}, 경도 {lon:f} 의 측정소코드를 확보하려 한 뒤 같은 좌표의 주소를 묻는다"))
def ensure_code_then_ask(world, lat, lon):
    run(world.api._ensure_station_code(lat, lon))
    world.address = run(world.api._get_address(lat, lon))


@when(parsers.parse("위도 {lat:f}, 경도 {lon:f} 의 측정소코드를 확보하려 한다"))
def ensure_code(world, lat, lon):
    run(world.api._ensure_station_code(lat, lon))


@when(parsers.parse('{seconds:d}초 뒤 Nominatim 이 시/도 "{province}", 시 "{city}"를 알려 주고 같은 좌표의 측정소코드를 다시 확보하려 한다'))
def retry_code_later(world, seconds, province, city):
    world.clock["now"] += seconds
    world.api._fetch.return_value = {"address": {"province": province, "city": city, "borough": "봉담읍"}}
    run(world.api._ensure_station_code(37.2, 126.8))


# ── 그러면 (Then) ────────────────────────────────────────────────────────────
@then(parsers.parse("Nominatim 요청은 {count:d}번이다"))
def request_count(world, count):
    assert world.api._fetch.await_count == count


@then(parsers.parse('주소는 "{expected}"이다'))
def address_is(world, expected):
    assert world.address == expected


@then(parsers.parse('측정소코드 조회에 넘긴 시/도는 "{name}"이다'))
def discover_region(world, name):
    assert world.api._discover_airkorea_station_code.call_args.args[2] == name


@then("측정소코드 조회는 하지 않았다")
def discover_not_called(world):
    world.api._discover_airkorea_station_code.assert_not_called()
    assert world.api._cached_station_code is None
