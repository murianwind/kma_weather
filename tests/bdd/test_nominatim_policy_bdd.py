"""BDD: Nominatim 이용 정책(호출 간격, 캐시, User-Agent) — features/nominatim_policy.feature"""
import asyncio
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
        # 실제 응답처럼 이벤트 루프에 한 번 양보한다 (그동안 다른 검색이 끼어들 수 있게)
        loop = asyncio.get_running_loop()
        turn = loop.create_future()
        loop.call_soon(turn.set_result, None)
        await turn
        return self._payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


@pytest.fixture
def world(monkeypatch):
    clock = {"now": START}
    w = World(clock=clock, requests=[], answers={}, hass=SimpleNamespace())

    async def advance(seconds):
        if w.get("cancel_next_wait"):
            w.cancel_next_wait = False
            raise asyncio.CancelledError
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
    world.result = run(geocoding.search_address(world.hass, address, api_key=world.get("api_key")))


# ── 조건 (Given) ─────────────────────────────────────────────────────────────
@given(parsers.parse('Nominatim 이 "{address}" 에 빈 목록을 준다'))
def answers_empty(world, address):
    world.answers[address] = []


@given(parsers.parse('Nominatim 이 "{address}" 에 연결 오류를 낸다'))
def answers_error(world, address):
    world.answers[address] = OSError("connection reset")


@given(parsers.parse('통합 항목의 API 키는 "{api_key}" 이다'))
def entry_api_key(world, api_key):
    world.api_key = world.api.api_key = api_key


@given(parsers.parse("Home Assistant 설치 ID 를 처음 읽는 데 {seconds:d}초가 걸린다"))
def slow_installation_id(world, monkeypatch, seconds):
    reads = []

    async def read_slowly(hass):
        if not reads:  # Home Assistant 는 처음 읽은 설치 ID 를 기억한다
            world.clock["now"] += seconds
        reads.append(hass)
        return "0123456789abcdef"
    monkeypatch.setattr(geocoding, "_installation_id", read_slowly)


@given(parsers.parse('Home Assistant 설치 ID 는 "{installation_id}" 이다'))
def installation_id(world, monkeypatch, installation_id):
    value = None if installation_id == "(읽지 못함)" else installation_id
    monkeypatch.setattr(geocoding, "_installation_id", AsyncMock(return_value=value))


# ── 만일 (When) ──────────────────────────────────────────────────────────────
@when(parsers.parse("{names} 를 한꺼번에 검색한다"))
def search_at_once(world, names):
    addresses = [name.strip().strip('"') for name in names.split(",")]

    async def all_at_once():
        return await asyncio.gather(*(geocoding.search_address(world.hass, a) for a in addresses))

    world.results = run(all_at_once())


@when(parsers.parse('"{address}" 을 검색한다'))
@when(parsers.parse('"{address}" 를 검색한다'))
def search_once(world, address):
    search(world, address)


@when(parsers.parse('"{address}" 을 검색하다가 기다리는 중에 취소된다'))
def search_cancelled_while_waiting(world, address):
    world.cancel_next_wait = True
    with pytest.raises(asyncio.CancelledError):
        search(world, address)


def reserve_turns(world, count):
    """호출 간격 차례만 count 개 받는다. 기다려야 하는 차례는 취소될 때까지 기다린 채로 둔다."""
    async def hold(seconds):
        world.turns.append(world.clock["now"] + seconds - START)
        await asyncio.get_running_loop().create_future()

    async def reserve():
        with patch("custom_components.kma_weather.geocoding.asyncio.sleep", side_effect=hold):
            for _ in range(count):
                task = asyncio.ensure_future(geocoding._GATE.wait_turn())
                await asyncio.wait([task], timeout=0)  # 차례를 예약할 때까지 한 번 돌린다
                if task.done():
                    world.turns.append(world.clock["now"] - START)
                world.waiting.append(task)

    world.loop.run_until_complete(reserve())


@when("요청 3개가 차례를 받은 뒤 두 번째가 기다리다 취소된다")
def reserve_three_cancel_second(world):
    world.loop = asyncio.new_event_loop()
    world.turns, world.waiting = [], []
    reserve_turns(world, 3)
    world.waiting[1].cancel()
    world.loop.run_until_complete(asyncio.wait([world.waiting[1]]))
    world.turns.pop(1)


@when("요청 2개가 더 차례를 받는다")
def reserve_two_more(world):
    reserve_turns(world, 2)
    for task in world.waiting:
        task.cancel()
    world.loop.run_until_complete(asyncio.wait(world.waiting))
    world.loop.close()


@when(parsers.parse('"{address}" 을 두 곳에서 동시에 검색하다가 먼저 부른 쪽이 취소된다'))
def search_twice_cancel_first(world, address):
    async def scenario():
        first = asyncio.ensure_future(geocoding.search_address(world.hass, address))
        second = asyncio.ensure_future(geocoding.search_address(world.hass, address))
        await asyncio.wait([first, second], timeout=0)  # 둘 다 진행 중인 검색을 기다리게 한다
        first.cancel()
        result = await second
        assert first.cancelled()
        return result

    world.result = run(scenario())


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


@then(parsers.parse("남은 요청의 차례는 {times} 초이다"))
def remaining_turns(world, times):
    assert world.turns == [float(t) for t in times.split(",")]


@then(parsers.parse("Nominatim 요청은 {count:d}번이다"))
def request_count(world, count):
    assert len(world.requests) == count


@then(parsers.parse('검색 결과는 위도 {lat:f}, 경도 {lon:f}, 이름 "{name}" 이다'))
def result_is(world, lat, lon, name):
    assert world.result == (lat, lon, name)


@then(parsers.parse('남은 쪽의 검색 결과는 위도 {lat:f}, 경도 {lon:f}, 이름 "{name}" 이다'))
def remaining_result_is(world, lat, lon, name):
    assert world.result == (lat, lon, name)


@then(parsers.parse('"{address}" 을 다시 검색해도 Nominatim 요청은 {count:d}번이다'))
def search_again_is_cached(world, address, count):
    search(world, address)
    assert len(world.requests) == count


@then(parsers.parse('두 검색 결과는 모두 위도 {lat:f}, 경도 {lon:f}, 이름 "{name}" 이다'))
def both_results_are(world, lat, lon, name):
    assert world.results == [(lat, lon, name), (lat, lon, name)]


@then("검색 결과는 찾지 못함이다")
def result_not_found(world):
    assert world.result == (None, None, None)


@then(parsers.parse('요청의 User-Agent 는 "{user_agent}" 이다'))
def sent_user_agent(world, user_agent):
    assert world.requests[-1]["headers"]["User-Agent"] == user_agent


@then(parsers.parse('요청의 Accept-Language 는 "{language}" 이다'))
def sent_language(world, language):
    assert world.requests[-1]["headers"]["Accept-Language"] == language


@then(parsers.parse('두 요청의 User-Agent 는 모두 "{user_agent}" 이다'))
def both_user_agents(world, user_agent):
    assert [r["headers"]["User-Agent"] for r in world.requests] == [user_agent, user_agent]
