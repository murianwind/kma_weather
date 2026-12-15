"""BDD: Nominatim 이용 정책(호출 간격, 캐시, User-Agent) — features/nominatim_policy.feature"""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from custom_components.kma_weather import api_kma, geocoding
from testkit.aio import run
from testkit.forecasts import make_api
from testkit.keywords import World

scenarios("features/nominatim_policy.feature")

START = 1000.0


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    async def json(self, content_type=None):
        return self._payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


@pytest.fixture
def world(monkeypatch):
    clock = {"now": START}
    w = World(clock=clock, requests=[], answers={}, hass=SimpleNamespace(installation_uuid=None))

    async def advance(seconds):
        clock["now"] += seconds

    def search_get(url, **kwargs):
        address = kwargs["params"]["q"]
        w.requests.append({"at": clock["now"], "url": url, **kwargs})
        answer = w.answers.get(address, [{"lat": "37.5", "lon": "127.0", "display_name": address}])
        if isinstance(answer, BaseException):
            raise answer
        return FakeResponse(answer)

    async def reverse_fetch(url, **kwargs):
        w.requests.append({"at": clock["now"], "url": url, **kwargs})
        return {"address": {"city": "서울특별시"}}

    session = MagicMock()
    session.get = search_get
    api = make_api()
    api._fetch = AsyncMock(side_effect=reverse_fetch)
    w.api = api

    monkeypatch.setattr(geocoding, "_monotonic", lambda: clock["now"])
    monkeypatch.setattr(api_kma, "_monotonic", lambda: clock["now"])
    monkeypatch.setattr(geocoding, "async_get_clientsession", lambda hass: session)
    with patch("custom_components.kma_weather.geocoding.asyncio.sleep", side_effect=advance):
        yield w


def search(world, address):
    world.result = run(geocoding.search_address(world.hass, address))


# ── 조건 (Given) ─────────────────────────────────────────────────────────────
@given(parsers.parse('Nominatim 이 "{address}" 에 빈 목록을 준다'))
def answers_empty(world, address):
    world.answers[address] = []


@given(parsers.parse('Nominatim 이 "{address}" 에 연결 오류를 낸다'))
def answers_error(world, address):
    world.answers[address] = OSError("connection reset")


@given(parsers.parse('Home Assistant 설치 UUID 는 "{uuid}" 이다'))
def installation_uuid(world, uuid):
    world.hass = SimpleNamespace(installation_uuid=None if uuid == "(없음)" else uuid)


# ── 만일 (When) ──────────────────────────────────────────────────────────────
@when(parsers.parse("{names} 를 한꺼번에 검색한다"))
def search_at_once(world, names):
    addresses = [name.strip().strip('"') for name in names.split(",")]

    async def all_at_once():
        return await asyncio.gather(*(geocoding.search_address(world.hass, a) for a in addresses))

    run(all_at_once())


@when(parsers.parse('"{address}" 을 검색한다'))
@when(parsers.parse('"{address}" 를 검색한다'))
def search_once(world, address):
    search(world, address)


@when(parsers.parse('{seconds:g}초 뒤에 "{address}" 을 검색한다'))
def search_later(world, seconds, address):
    world.clock["now"] += seconds
    search(world, address)


@when(parsers.parse("위도 {lat:f}, 경도 {lon:f} 의 주소를 찾는다"))
def reverse_lookup(world, lat, lon):
    run(world.api._get_address(lat, lon))


@when("서로 다른 주소 64개를 차례로 검색한다")
def search_many(world):
    for n in range(1, 65):
        search(world, f"주소{n}")


@when("새 주소 하나를 더 검색한다")
def search_new_one(world):
    search(world, "새 주소")


@when("첫 번째 주소를 다시 검색한다")
def search_first_again(world):
    search(world, "주소1")


# ── 그러면 (Then) ────────────────────────────────────────────────────────────
@then(parsers.parse("Nominatim 요청 시각은 {times} 초이다"))
def request_times(world, times):
    expected = [float(t) for t in times.split(",")]
    assert [r["at"] - START for r in world.requests] == expected


@then(parsers.parse("Nominatim 요청은 {count:d}번이다"))
def request_count(world, count):
    assert len(world.requests) == count


@then(parsers.parse('검색 결과는 위도 {lat:f}, 경도 {lon:f}, 이름 "{name}" 이다'))
def result_is(world, lat, lon, name):
    assert world.result == (lat, lon, name)


@then("검색 결과는 찾지 못함이다")
def result_not_found(world):
    assert world.result == (None, None, None)


@then(parsers.parse('요청의 User-Agent 는 "{user_agent}" 이다'))
def sent_user_agent(world, user_agent):
    assert world.requests[-1]["headers"]["User-Agent"] == user_agent


@then(parsers.parse('요청의 Accept-Language 는 "{language}" 이다'))
def sent_language(world, language):
    assert world.requests[-1]["headers"]["Accept-Language"] == language
