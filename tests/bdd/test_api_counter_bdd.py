"""BDD: API 호출 카운터·구역 변경 — features/api_counter.feature"""
import logging
from unittest.mock import MagicMock

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from custom_components.kma_weather import area_codes as area_codes_module
from testkit.aio import run
from testkit.factories import make_coordinator
from testkit.keywords import World
from freezegun import freeze_time

scenarios("features/api_counter.feature")


@pytest.fixture
def world():
    area_codes_module.load_area_data()
    return World()


# ── 조건 (Given) ─────────────────────────────────────────────────────────────
@given(parsers.parse("어제 날짜로 단기예보 호출 {n:d}회가 집계되어 있다"))
def counted_yesterday(world, n):
    world.coord = make_coordinator()
    shared = world.coord._shared_counts
    shared["단기예보"], shared["date"] = n, "20260101"
    world.coord._save_api_calls = MagicMock(return_value=None)
    world.coord.hass.async_create_task = MagicMock(side_effect=lambda c: getattr(c, "close", lambda: None)())


@given(parsers.parse('어제 날짜로 단기예보 {short:d}회와 기상특보 {warn:d}회 호출이 "{reason}" 이유로 집계되어 있다'))
def counted_yesterday_with_reason(world, short, warn, reason):
    counted_yesterday(world, short)
    shared = world.coord._shared_counts
    shared["기상특보"], shared["last_reason"] = warn, reason


@given(parsers.parse('호출 수 사전에 이전 버전의 중지 표시 "{name}"가 남아 있다'))
def legacy_stop_marker(world, name):
    world.coord._shared_counts["api_중지"] = name


@given(parsers.parse("오늘 다른 기기들이 단기예보 {short:d}회와 기상특보 {warn:d}회를 호출해 두었다"))
def counted_by_other_devices(world, short, warn):
    world.coord = make_coordinator()
    shared = world.coord._shared_counts
    shared["단기예보"], shared["기상특보"], shared["date"] = short, warn, "20260102"
    world.saved = {}

    async def save(data):
        world.saved = data
    world.coord._api_call_store = MagicMock(async_save=save)


@given("다른 기기의 코디네이터가 알림을 받다가 오류를 낸다")
def other_coordinator_fails(world):
    world.coord = make_coordinator()
    other = MagicMock()
    other.async_update_listeners.side_effect = RuntimeError("boom")
    world.coord.hass.data = {"kma_weather": {"other": other}}
    world.coord.async_update_listeners = MagicMock()


@given("서울에서 구역코드를 한 번 계산해 둔 코디네이터가 있다")
def resolved_in_seoul(world):
    world.coord = make_coordinator()
    world.coord._resolve_area_codes(37.56, 126.98)
    kind = world.coord.api._pollen_cache["pine"]
    kind["today"] = 5
    world.coord._wf_pm_today = "맑음"


# ── 실행 (When) ──────────────────────────────────────────────────────────────
@when("오늘 처음으로 단기예보 API 가 호출된다")
def first_call_today(world):
    with freeze_time("2026-01-02 10:00:00+09:00"):
        world.coord.api._call_counter_ref("단기예보")


@when(parsers.parse('오늘 처음으로 단기예보 API 가 "{reason}" 이유로 호출된다'))
def first_call_today_with_reason(world, reason):
    world.coord._inject_counter(reason)
    first_call_today(world)


@when("이 기기가 호출 수를 저장한다")
def save_counts(world):
    with freeze_time("2026-01-02 10:00:00+09:00"):
        run(world.coord._save_api_calls())


@when("API 호출 카운터 알림을 보낸다")
def notify(world, caplog):
    caplog.set_level(logging.DEBUG, logger="custom_components.kma_weather.api_counter")
    run(world.coord._notify_api_counter_listeners())
    world.caplog = caplog


@when("부산으로 위치가 옮겨져 구역코드를 다시 계산한다")
def moved_to_busan(world):
    world.coord._resolve_area_codes(35.18, 129.07)


# ── 결과 (Then) ──────────────────────────────────────────────────────────────
@then(parsers.parse("공유 카운터의 단기예보는 {n:d} 이다"))
def shared_count(world, n):
    assert world.coord._shared_counts["단기예보"] == n


@then("카운터 저장이 예약된다")
def save_scheduled(world):
    assert world.coord.hass.async_create_task.called


@then("알림 실패가 디버그 로그에 남는다")
def failure_logged(world):
    msgs = [r.getMessage() for r in world.caplog.records if r.levelno == logging.DEBUG]
    assert any("카운터 알림" in m and "boom" in m for m in msgs)


@then("꽃가루 캐시와 오후 요약이 비워져 있다")
def caches_cleared(world):
    assert world.coord.api._pollen_cache["pine"]["today"] is None
    assert world.coord._wf_pm_today is None


@then(parsers.parse("API 호출 횟수 합계는 {total:d} 이다"))
def call_total(world, total):
    assert world.coord.api_call_total() == total


@then(parsers.parse('집계일은 "{day}" 이다'))
def counted_day(world, day):
    assert world.coord._shared_counts["date"] == day


@then(parsers.parse('마지막 호출 이유는 "{reason}" 이다'))
def last_reason(world, reason):
    assert world.coord._shared_counts["last_reason"] == reason


@then(parsers.parse("저장된 {name} 호출 수는 {n:d} 이다"))
def saved_count(world, name, n):
    assert world.saved[name] == n


@then(parsers.parse('저장된 집계일은 "{day}" 이다'))
def saved_day(world, day):
    assert world.saved["date"] == day
