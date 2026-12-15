"""BDD: 코디네이터가 만드는 API 객체 — features/api_construction.feature (실제 Home Assistant)"""
from contextlib import nullcontext
from unittest.mock import AsyncMock, patch

import pytest
from pytest_bdd import given, parsers, scenarios, then, when
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.kma_weather.const import DOMAIN
from custom_components.kma_weather.coordinator import KMAWeatherUpdateCoordinator
from testkit.aio import run_on

scenarios("features/api_construction.feature")


@pytest.fixture
def world():
    return {"data": {"api_key": "TEST_KEY", "location_entity": ""}}


@given(parsers.parse('설치 ID 가 "{installation_id}" 인 Home Assistant 가 있다'))
def hass_with_installation_id(hass, hass_storage, installation_id):
    # Home Assistant 가 설치 ID 를 보관하는 저장소(core.uuid)에 미리 넣어 둔다
    hass_storage["core.uuid"] = {"version": 1, "key": "core.uuid", "data": {"uuid": installation_id}}


@given("설치 ID 를 읽지 못하는 Home Assistant 가 있다")
def hass_without_installation_id(world):
    world["instance_id_error"] = OSError("저장소를 읽을 수 없음")


@given(parsers.parse('설정 항목에 기온구역 "{temp}", 육상구역 "{land}" 이 들어 있다'))
def entry_with_region_ids(world, temp, land):
    world["data"].update({"reg_id_temp": temp, "reg_id_land": land})


@when("코디네이터가 만들어진다")
def build_coordinator(hass, world):
    async def build():
        entry = MockConfigEntry(domain=DOMAIN, data=world["data"], entry_id="api_construction")
        return KMAWeatherUpdateCoordinator(hass, entry)
    world["coordinator"] = run_on(hass, build())


@when("API 가 좌표의 주소를 조회한다")
def look_up_address(hass, world):
    api = world["coordinator"].api
    api._fetch = AsyncMock(return_value={"address": {"city": "서울특별시"}})
    error = world.get("instance_id_error")
    unreadable = patch("homeassistant.helpers.instance_id.async_get", AsyncMock(side_effect=error)) if error else nullcontext()
    with unreadable:
        run_on(hass, api._get_address(37.56, 126.98))
    world["sent_headers"] = api._fetch.await_args.kwargs["headers"]


@then(parsers.parse('주소 조회 요청의 User-Agent 는 "{expected}" 이다'))
def user_agent_is(world, expected):
    assert world["sent_headers"]["User-Agent"] == expected


@then("API 에는 기온구역과 육상구역이 저장되어 있지 않다")
def no_region_ids_on_api(world):
    api = world["coordinator"].api
    assert not hasattr(api, "reg_id_temp")
    assert not hasattr(api, "reg_id_land")
