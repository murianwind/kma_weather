"""데이터 드리븐: 공통 호출(_fetch)의 재시도와 최종 실패 로그 — tests/data_driven/cases/fetch_retry.csv

예외 종류·HTTP 상태·응답 본문 형식에 따라 한 번 더 재시도하거나 바로 포기한다.
에어코리아는 15초 안에 응답하지 않는 일이 잦아 호출자가 fail_log_level 로 최종 실패 로그 레벨을 낮출 수 있다.
"""
import asyncio
import logging
from unittest.mock import MagicMock, patch

import aiohttp
import pytest

from custom_components.kma_weather.api_kma import KMAWeatherAPI
from testkit.aio import run
from testkit.factories import scripted_session
from testkit.tables import read_csv, table_params

OUTCOMES = {
    "정상": '{"ok": 1}',
    "Timeout": asyncio.TimeoutError,
    "연결끊김": aiohttp.ServerDisconnectedError,
    "예외500": lambda: aiohttp.ClientResponseError(MagicMock(), (), status=500),
    "예외503": lambda: aiohttp.ClientResponseError(MagicMock(), (), status=503),
    "예외400": lambda: aiohttp.ClientResponseError(MagicMock(), (), status=400),
    "ValueError": lambda: ValueError("boom"),
    "HTTP429": 429, "HTTP500": 500, "HTTP502": 502, "HTTP503": 503, "HTTP504": 504,
    "HTTP401": 401, "HTTP403": 403, "HTTP404": 404,
    "비JSON": "<xml>NOT JSON</xml>", "JSON배열": "[1, 2]",
}
EXPECTED = {"ok": {"ok": 1}, "(None)": None}
EXPECTED.update({f"http:{code}": {"_http_error": str(code)} for code in (401, 403, 404, 429, 500, 502, 503, 504)})


def outcome(token):
    value = OUTCOMES[token]
    if isinstance(value, type) and issubclass(value, BaseException):
        return value()
    return value() if callable(value) else value


@pytest.mark.parametrize(
    "row", table_params(read_csv("fetch_retry.csv"), lambda r: f"{r['분류']}[{r['시도_순서']}]"))
def test_fetch_retry_and_failure_log(row, caplog):
    """
    [Given] 시도마다 정해진 결과(정상/예외/HTTP 상태)를 내놓는 세션과 최종 실패 로그 레벨
    [When]  _fetch 호출
    [Then]  시도 횟수, 반환값, WARNING/ERROR 로그 건수와 문구가 표의 기대값과 같다
    """
    session, calls = scripted_session([outcome(t) for t in row["시도_순서"].split(";")])
    api = KMAWeatherAPI(session, "key")
    extra = {"fail_log_level": logging.DEBUG} if row["fail_log_level"] == "DEBUG" else {}

    with caplog.at_level(logging.DEBUG):
        result = run(api._fetch("http://example.com", {}, **extra))

    assert calls["n"] == int(row["기대_시도횟수"])
    assert result == EXPECTED[row["기대_결과"]]
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == int(row["기대_WARNING"])
    assert len([r for r in caplog.records if r.levelno == logging.ERROR]) == int(row["기대_ERROR"])
    if row["기대_로그문구"] != "-":
        assert all(phrase in caplog.text for phrase in row["기대_로그문구"].split(";"))


# ── 요청 timeout 은 항상 aiohttp.ClientTimeout ───────────────────────────────
def timeout_of_request(call, argument):
    """호출 경로별로 실제 요청에 실린 timeout 인자를 모아 돌려준다."""
    from custom_components.kma_weather.geocoding import search_address
    from custom_components.kma_weather.config_flow import _validate_api_key
    from testkit.airkorea_pages import PageResponse, PageSession
    from testkit.factories import make_api

    if call == "fetch":
        session, calls = scripted_session(['{"ok": 1}'])
        api = KMAWeatherAPI(session, "key")
        kwargs = {} if argument == "(없음)" else {"timeout": int(argument)}
        run(api._fetch("http://example.com", {}, **kwargs))
        return calls["kwargs"][0]["timeout"]
    if call in ("discover", "chart"):
        key_page = PageResponse(text="var key = 'k';")
        outcomes = [PageResponse(text="")] if call == "discover" else [key_page, PageResponse(payload={"charts": []})]
        pages = PageSession(outcomes)
        with patch.object(aiohttp, "ClientSession", lambda: pages):
            api = make_api()
            if call == "discover":
                run(REAL_DISCOVER(api, 37.5, 127.0, "서울"))
            else:
                run(api._fetch_page_air_quality("111312"))
        return pages.timeouts[0]
    if call == "warning_page":
        session, calls = scripted_session(["<html></html>"])
        api = KMAWeatherAPI(session, "key")
        run(api._fetch_page_warnings_for_area("서울동북권"))
        return calls["kwargs"][0]["timeout"]
    module = "custom_components.kma_weather.geocoding" if call == "geocode" else "custom_components.kma_weather.config_flow"
    session, calls = scripted_session(["[]" if call == "geocode" else '{"response": {"header": {"resultCode": "00"}}}'])
    target = "async_get_clientsession" if call == "geocode" else "aiohttp_client.async_get_clientsession"
    with patch(f"{module}.{target}", return_value=session):
        if call == "geocode":
            run(search_address(MagicMock(), "서울"))
        else:
            run(_validate_api_key(MagicMock(), "key"))
    return calls["kwargs"][0]["timeout"]


REAL_DISCOVER = KMAWeatherAPI._discover_airkorea_station_code  # conftest 가 기본으로 None 을 돌려주게 막아 둔 원본


@pytest.mark.parametrize("row", table_params(read_csv("request_timeouts.csv"), lambda r: r["분류"]))
def test_request_timeout_is_client_timeout(row):
    """
    [Given] 외부 요청을 보내는 모든 호출 경로 (공통 호출·에어코리아 페이지·특보 페이지·지오코딩·키 검증)
    [When]  요청을 보낸다
    [Then]  timeout 이 정수가 아니라 aiohttp.ClientTimeout(total=기대 초) 로 실린다
    """
    timeout = timeout_of_request(row["호출"], row["인자"])

    assert isinstance(timeout, aiohttp.ClientTimeout)
    assert timeout.total == int(row["기대_total"])
