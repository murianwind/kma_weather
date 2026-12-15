"""데이터 드리븐: KMAWeatherAPI 생성자와 역지오코딩 — 표(tests/data_driven/cases/*.csv)만 고치면 케이스가 늘어난다.

  api_key_decode.csv   생성자가 API 키를 디코딩하는 규칙
  user_agent.csv       Nominatim User-Agent 를 정하는 규칙 (만든 값 + 실제 요청 헤더)
  address_lookup.csv   _get_address 가 응답을 표시 주소로 바꾸고 실패 시 좌표로 대체하는 규칙
"""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.kma_weather import geocoding
from custom_components.kma_weather.api_kma import KMAWeatherAPI
from testkit.aio import run
from testkit.factories import scripted_session
from testkit.tables import read_csv, table_params

LAT, LON = 37.56, 126.98
COORDINATES = "37.5600, 126.9800"


@pytest.mark.parametrize("row", table_params(read_csv("api_key_decode.csv"), lambda r: r["분류"]))
def test_api_key_is_decoded_once(row):
    """
    [Given] 인코딩됐거나 그렇지 않은 API 키 문자열
    [When]  KMAWeatherAPI 를 만든다
    [Then]  api_key 는 한 번만 디코딩된 값이고, 입력 원본은 따로 보관된다
    """
    api = KMAWeatherAPI(None, row["입력"])

    assert api.api_key == row["기대_api_key"]
    assert api._raw_api_key == row["입력"]


def installation_id_of(row):
    """표의 설치ID 를 _installation_id 의 결과로 돌려주는 가짜 (실제 설치 ID 읽기는 api_construction.feature)."""
    return AsyncMock(return_value=None if row["설치ID"] == "(없음)" else row["설치ID"])


def api_key_of(row):
    return "" if row["api_key"] == "(없음)" else row["api_key"]


USER_AGENT_ROWS = table_params(read_csv("user_agent.csv"), lambda r: r["분류"])


@pytest.mark.parametrize("row", USER_AGENT_ROWS)
def test_nominatim_user_agent(row):
    """
    [Given] 표의 설치 ID(읽지 못하면 없음)와 API 키
    [When]  User-Agent 를 만든다
    [Then]  표의 값이다 (설치 ID 앞 12자리, 없으면 키 해시 앞 12자리, 둘 다 없으면 앱 이름만)
    """
    with patch.object(geocoding, "_installation_id", installation_id_of(row)):
        assert run(geocoding.user_agent(None, api_key_of(row))) == row["기대_User-Agent"]


@pytest.mark.parametrize("row", USER_AGENT_ROWS)
def test_address_request_sends_user_agent_and_korean(row):
    """
    [Given] 정상 응답을 주는 Nominatim 과 표의 설치 ID/키
    [When]  _get_address 를 호출한다
    [Then]  요청 헤더에 그 User-Agent 와 Accept-Language=ko 가 실린다
    """
    session, _ = scripted_session([json.dumps({"address": {"city": "서울특별시"}})])
    sent = {}
    original_get = session.get

    def spy_get(*args, **kwargs):
        sent.update(kwargs)
        return original_get(*args, **kwargs)

    session.get = spy_get
    api = KMAWeatherAPI(session, api_key_of(row))

    with patch.object(geocoding, "_installation_id", installation_id_of(row)):
        run(api._get_address(LAT, LON))

    assert sent["headers"] == {"User-Agent": row["기대_User-Agent"], "Accept-Language": "ko"}


@pytest.mark.parametrize("not_hass", [None, MagicMock(), SimpleNamespace(data={})], ids=["없음", "MagicMock", "다른 객체"])
def test_installation_id_needs_home_assistant(not_hass):
    """
    [Given] Home Assistant 객체가 아닌 값
    [When]  설치 ID 를 읽는다
    [Then]  Home Assistant 의 설치 ID 저장소를 건드리지 않고 None 이다
    """
    with patch("homeassistant.helpers.instance_id.async_get", AsyncMock(return_value="x")) as read:
        assert run(geocoding._installation_id(not_hass)) is None
    read.assert_not_awaited()


def address_outcomes(token):
    if token == "(빈 JSON)":
        return ["{}"]
    if token == "(Timeout)":
        return [TimeoutError(), TimeoutError()]
    if token in ("(HTTP500)", "(HTTP429)"):
        return [int(token[5:8])] * 2
    if token == "(주소 없음)":
        return [json.dumps({"address": {}})]
    return [json.dumps({"address": dict(pair.split("=") for pair in token.split(";"))})]


@pytest.mark.parametrize("row", table_params(read_csv("address_lookup.csv"), lambda r: r["분류"]))
def test_get_address(row):
    """
    [Given] Nominatim 이 행정 단위별 주소 / 빈 응답 / 오류를 돌려줌
    [When]  _get_address 를 호출한다
    [Then]  시·구·동을 공백으로 이은 문자열, 실패하면 좌표 문자열 (예외는 밖으로 나가지 않음)
    """
    session, _ = scripted_session(address_outcomes(row["응답"]))
    api = KMAWeatherAPI(session, "key")

    expected = COORDINATES if row["기대"] == "(좌표)" else row["기대"]
    assert run(api._get_address(LAT, LON)) == expected
