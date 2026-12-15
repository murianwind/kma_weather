"""데이터 드리븐: 천문 정보 서비스 입력 처리 — 시각 해석 / 주소 지오코딩 / 계산 전 점검 순서.

  time_parse.csv            _parse_time_str 의 입력 → 시각/오류
  geocode_results.csv       geocoding.search_address 의 Nominatim 응답 → 좌표
  astro_service_errors.csv  _handle_get_astronomical_info 가 계산 전에 거르는 입력·환경 오류
  astro_coordinator_pick.csv 통합 항목이 여러 개일 때 계산에 쓰는 항목
(천문 계산 자체는 test_astronomy_data.py 와 features/astronomical_service.feature)
"""
from datetime import datetime, time, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
from homeassistant.core import ServiceCall
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.kma_weather.__init__ import _handle_get_astronomical_info, _parse_time_str
from custom_components.kma_weather.const import DOMAIN
from custom_components.kma_weather.geocoding import search_address
from testkit.tables import read_csv, table_params

KST = ZoneInfo("Asia/Seoul")
NONE = "(None)"


# ── _parse_time_str ───────────────────────────────────────────────────────────
@pytest.mark.parametrize("row", table_params(read_csv("time_parse.csv"), lambda r: f"{r['분류']}[{r['입력']}]"))
def test_parse_time_str(row):
    """
    [Given] 서비스에 입력한 시각 문자열
    [When]  _parse_time_str 로 해석한다
    [Then]  시각이 되거나, 빈 값/형식 오류는 안내 문구가 담긴 HomeAssistantError
    """
    text = "" if row["입력"] == "(빈 값)" else row["입력"]

    if row["기대"].startswith("오류:"):
        with pytest.raises(HomeAssistantError, match=row["기대"].removeprefix("오류:")):
            _parse_time_str(text)
    else:
        assert _parse_time_str(text) == time.fromisoformat(row["기대"])


# ── geocoding.search_address ─────────────────────────────────────────────────
GEOCODE_URL = "https://nominatim.openstreetmap.org/search"


def register_geocode(aioclient_mock, token):
    if token == "(연결 오류)":
        aioclient_mock.get(GEOCODE_URL, exc=Exception("Conn Error"))
    elif token == "(빈 목록)":
        aioclient_mock.get(GEOCODE_URL, json=[])
    else:
        fields = dict(pair.split("=") for pair in token.split(";"))
        first = {"lat": fields["lat"], "lon": fields["lon"]}
        if "name" in fields:
            first["display_name"] = fields["name"]
        aioclient_mock.get(GEOCODE_URL, json=[first])


@pytest.mark.parametrize("row", table_params(read_csv("geocode_results.csv"), lambda r: r["분류"]))
async def test_search_address(row, hass, aioclient_mock):
    """
    [Given] Nominatim 이 표의 응답(결과 / 빈 목록 / 이상한 값 / 연결 오류)을 돌려줌
    [When]  한국어 주소를 위·경도로 바꾼다
    [Then]  첫 결과의 (위도, 경도, 이름), 실패하면 (None, None, None) — 예외는 밖으로 나가지 않는다
    """
    register_geocode(aioclient_mock, row["응답"])

    result = await search_address(hass, "주소")

    if row["기대"] == "(실패)":
        assert result == (None, None, None)
    else:
        lat, lon, name = row["기대"].split(";")
        assert result == (float(lat), float(lon), None if name == NONE else name)


# ── _handle_get_astronomical_info: 계산 전 점검 ──────────────────────────────
def build_call(hass, row):
    data = {"address": " " if row["주소"] == "(공백)" else row["주소"]}
    if row["날짜"] != "(없음)":
        data["date"] = datetime.now(KST).date() + timedelta(days=int(row["날짜"]))
    if row["시각"] != "(없음)":
        data["time"] = row["시각"]
    call = MagicMock(spec=ServiceCall)
    call.hass, call.data = hass, data
    return call


def fake_coordinator(ready: bool):
    """천문 라이브러리 준비 여부와 계산 결과만 정한 coordinator 대역."""
    coordinator = MagicMock()
    coordinator.astronomy_ready = ready
    coordinator.calc_astronomical_for_date = AsyncMock(return_value={"error": "Unknown Calc Error"})
    return coordinator


def load_entries(hass, setup_order: list[str], loaded_order: list[str], ready: dict[str, bool]) -> dict:
    """설정 순서대로 config entry 를 등록하고, 불러온 순서대로 hass.data 에 coordinator 를 넣는다.

    loaded_order 에만 있는 이름은 설정 목록에 없이 불러온 항목(준비됨)이 된다.
    """
    for name in setup_order:
        MockConfigEntry(domain=DOMAIN, title=name, entry_id=f"entry_{name}").add_to_hass(hass)
    coordinators = {name: fake_coordinator(ready.get(name, True)) for name in loaded_order}
    hass.data[DOMAIN] = {f"entry_{name}": coordinators[name] for name in loaded_order}
    return coordinators


def prepare_environment(hass, token):
    """환경 토큰: 통합없음 / 라이브러리없음 / 계산오류 / 정상준비 (뒤로 갈수록 더 준비된 상태)."""
    if token == "통합없음":
        hass.data[DOMAIN] = {}
        return
    load_entries(hass, ["entry"], ["entry"], {"entry": token != "라이브러리없음"})


@pytest.mark.parametrize("row", table_params(read_csv("astro_service_errors.csv"), lambda r: r["분류"]))
async def test_astro_service_rejects_before_calculation(row, hass):
    """
    [Given] 입력(주소·날짜·시각)과 환경(지오코딩·통합·천문 라이브러리)이 표와 같음
    [When]  천문 정보 서비스를 호출한다
    [Then]  첫 번째로 걸리는 점검에서 안내 문구가 담긴 HomeAssistantError 가 난다
    """
    prepare_environment(hass, row["환경"])
    coords = (None, None, None) if row["좌표"] == "(실패)" else (*map(float, row["좌표"].split(";")), "서울")

    with patch("custom_components.kma_weather.geocoding.search_address", AsyncMock(return_value=coords)):
        with pytest.raises(HomeAssistantError, match=row["기대_오류"]):
            await _handle_get_astronomical_info(build_call(hass, row))


# ── _handle_get_astronomical_info: 계산에 쓸 항목 고르기 ─────────────────────
@pytest.mark.parametrize("row", table_params(read_csv("astro_coordinator_pick.csv"), lambda r: r["분류"]))
async def test_astro_service_picks_ready_entry_in_setup_order(row, hass):
    """
    [Given] 통합 항목 여러 개(설정 순서, 불러온 순서, 천문 라이브러리 준비 여부가 표와 같음)
    [When]  천문 정보 서비스를 정상 입력으로 호출한다
    [Then]  설정 순서상 천문 라이브러리가 준비된 첫 항목으로 계산하고 호출 카운터도 그 항목에만 쌓는다.
            준비된 항목이 없으면 안내 문구가 담긴 HomeAssistantError
    """
    pairs = [item.split(":") for item in row["항목"].split(";")]
    setup_order = [name for name, _ in pairs]
    loaded_order = {"(같음)": setup_order, "(없음)": []}.get(row["불러온순서"]) or row["불러온순서"].split(";")
    coordinators = load_entries(hass, setup_order, loaded_order, {name: flag == "O" for name, flag in pairs})
    for coordinator in coordinators.values():
        coordinator.calc_astronomical_for_date = AsyncMock(return_value={"sunrise": "06:00"})
    call = build_call(hass, {"주소": "서울", "날짜": "0", "시각": "(없음)"})

    with patch("custom_components.kma_weather.geocoding.search_address", AsyncMock(return_value=(37.5, 126.9, "서울"))):
        if row["기대"].startswith("오류:"):
            with pytest.raises(HomeAssistantError, match=row["기대"].removeprefix("오류:")):
                await _handle_get_astronomical_info(call)
            return
        result = await _handle_get_astronomical_info(call)

    assert result["sunrise"] == "06:00"
    used = {name for name, c in coordinators.items() if c.calc_astronomical_for_date.await_count}
    counted = {name for name, c in coordinators.items() if c._inject_counter.call_count}
    assert used == counted == {row["기대"]}



async def test_astro_service_geocodes_with_first_loaded_entry_api_key(hass):
    """
    [Given] 통합 항목 두 개(설정 순서 A, B)가 불러와져 있고 각각 API 키가 다름
    [When]  천문 정보 서비스를 호출한다
    [Then]  주소 검색에는 설정 순서상 첫 항목의 API 키가 넘어간다 (설치 ID 를 못 읽을 때 User-Agent 를 정하는 데만 쓰임)
    """
    coordinators = load_entries(hass, ["A", "B"], ["B", "A"], {"A": True, "B": True})
    for name, coordinator in coordinators.items():
        coordinator.api.api_key = f"key_{name}"
        coordinator.calc_astronomical_for_date = AsyncMock(return_value={"sunrise": "06:00"})
    search = AsyncMock(return_value=(37.5, 126.9, "서울"))

    with patch("custom_components.kma_weather.geocoding.search_address", search):
        await _handle_get_astronomical_info(build_call(hass, {"주소": "서울", "날짜": "0", "시각": "(없음)"}))

    search.assert_awaited_once_with(hass, "서울", api_key="key_A")


@pytest.mark.parametrize(("setup_order", "loaded_order"), [([], []), (["A"], []), ([], ["X"])],
                         ids=["통합 없음", "설정만 있고 불러오지 않음", "설정 목록에 없이 불러옴"])
async def test_astro_service_geocodes_without_api_key_when_no_listed_entry_is_loaded(hass, setup_order, loaded_order):
    """
    [Given] 설정 목록에 있으면서 불러온 통합 항목이 없음
    [When]  천문 정보 서비스를 호출한다
    [Then]  주소 검색에는 API 키 없이(None) 넘어간다 (그 뒤 "등록되지 않음" 안내로 끝난다)
    """
    load_entries(hass, setup_order, loaded_order, {})
    search = AsyncMock(return_value=(37.5, 126.9, "서울"))

    with patch("custom_components.kma_weather.geocoding.search_address", search):
        with pytest.raises(HomeAssistantError, match="등록되지 않았습니다"):
            await _handle_get_astronomical_info(build_call(hass, {"주소": "서울", "날짜": "0", "시각": "(없음)"}))

    search.assert_awaited_once_with(hass, "서울", api_key=None)
