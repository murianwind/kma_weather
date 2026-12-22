"""BDD: 단기예보를 받지 못한 갱신은 실패로 알린다 — features/short_term_failure.feature"""
from unittest.mock import AsyncMock

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from testkit.aio import run
from testkit.factories import kst, make_api
from testkit.keywords import World

scenarios("features/short_term_failure.feature")

SLOT = {"fcstDate": "20260411", "fcstTime": "1200", "category": "TMP", "fcstValue": "20"}
RESPONSES = {
    "정상": {"response": {"header": {"resultCode": "00"}, "body": {"items": {"item": [SLOT]}}}},
    "응답 없음": None,
    "HTTP 503 오류": {"_http_error": "503"},
    "일일 요청 한도 초과(resultCode 22)": {"response": {"header": {"resultCode": "22"}}},
    "빈 항목": {"response": {"header": {"resultCode": "00"}, "body": {"items": ""}}},
    "미신청(resultCode 30)": {"response": {"header": {"resultCode": "30"}}},
}


@pytest.fixture
def world():
    return World()


# ── 조건 (Given) ─────────────────────────────────────────────────────────────
@given("단기예보 말고는 모두 가짜로 대체된 API 가 있다")
def stubbed_api(world):
    api = make_api()
    api._get_mid_term = AsyncMock(return_value=(None, None, kst(2026, 4, 10, 18)))
    api._get_air_quality = AsyncMock(return_value={})
    api._get_address = AsyncMock(return_value="서울시")
    api._get_warning = AsyncMock(return_value="특보없음")
    api._get_pollen = AsyncMock(return_value=None)
    api._get_uv_index = AsyncMock(return_value=None)
    world.api = api


@given(parsers.parse('단기예보 API 가 "{kind}" 응답을 준다'))
def short_response(world, kind):
    world.api._fetch = AsyncMock(return_value=RESPONSES[kind])


# ── 만일 (When) ──────────────────────────────────────────────────────────────
@when("데이터를 가져온다")
def fetch(world):
    world.data = run(world.api.fetch_data(
        lat=37.56, lon=126.98, nx=60, ny=127, reg_id_temp="11B10101", reg_id_land="11B00000",
        warn_area_code="L1100200", pollen_area_no="", pollen_area_name=""))


# ── 그러면 (Then) ────────────────────────────────────────────────────────────
@then(parsers.parse('가져온 데이터의 단기예보 실패 표시는 "{mark}"이다'))
def short_failed_mark(world, mark):
    assert bool(world.data.get("_short_failed")) is (mark == "있음")
