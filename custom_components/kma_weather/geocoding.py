"""Nominatim(OpenStreetMap) 지오코딩을 한곳에 모은 모듈.

주소 → 좌표(천문 정보 액션)와 좌표 → 주소(날씨 갱신)가 같은 규칙을 따르게 한다.
Nominatim 이용 정책(https://operations.osmfoundation.org/policies/nominatim/):
  - 초당 1회 이하 호출 → 두 호출이 프로세스 전체에서 하나의 호출 간격(_GATE)을 나눠 쓴다.
  - 결과 캐싱 → 주소 검색은 여기서, 좌표의 주소는 api_kma 의 좌표별 캐시가 맡는다.
  - 앱을 알아볼 수 있는 User-Agent → user_agent 한 곳에서 Home Assistant 설치 ID 로 만든다.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections import OrderedDict
from typing import Awaitable, Callable

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers import instance_id
from homeassistant.helpers.aiohttp_client import async_get_clientsession

_LOGGER = logging.getLogger(__name__)

NOMINATIM_URL = "https://nominatim.openstreetmap.org"
_USER_AGENT_BASE = "HomeAssistant-KMA-Weather"
_MIN_INTERVAL = 1.0                 # 요청 사이 최소 간격(초)
_SEARCH_TIMEOUT = 10                # 주소 검색 제한 시간(초)
_REVERSE_TIMEOUT = 5                # 좌표의 주소 조회 제한 시간(초)
_SEARCH_FOUND_TTL = 24 * 3600.0     # 찾은 주소를 다시 묻지 않는 시간(초)
_SEARCH_MISS_TTL = 300.0            # 찾지 못한 주소를 다시 묻지 않는 시간(초)
_SEARCH_CACHE_SIZE = 64             # 기억하는 주소 검색 결과 수

_monotonic = time.monotonic         # 테스트에서 시계를 바꿔 끼울 수 있게 모듈 이름으로 둔다

GeocodeResult = tuple[float | None, float | None, str | None]
_NOT_FOUND: GeocodeResult = (None, None, None)


async def _installation_id(hass: HomeAssistant | None) -> str | None:
    """Home Assistant 설치 ID. Home Assistant 객체가 아니거나 읽지 못하면 None."""
    if not isinstance(hass, HomeAssistant):
        return None
    try:
        return await instance_id.async_get(hass)
    except Exception as err:  # noqa: BLE001 - 설치 ID 가 없어도 요청은 보낸다
        _LOGGER.debug("Home Assistant 설치 ID 를 읽지 못함: %s", err)
        return None


async def user_agent(hass: HomeAssistant | None, api_key: str | None = None) -> str:
    """설치마다 다른 User-Agent. 설치 ID 앞 12자리, 없으면 API 키 SHA-1 앞 12자리, 둘 다 없으면 앱 이름만."""
    installation = await _installation_id(hass)
    if installation:
        return f"{_USER_AGENT_BASE}/{installation.replace('-', '')[:12]}"
    if api_key:
        return f"{_USER_AGENT_BASE}/{hashlib.sha1(api_key.encode()).hexdigest()[:12]}"
    return _USER_AGENT_BASE


def request_headers(user_agent: str) -> dict[str, str]:
    return {"User-Agent": user_agent, "Accept-Language": "ko"}


class RequestGate:
    """요청이 _MIN_INTERVAL 초보다 촘촘히 나가지 않게 차례를 정한다.

    차례(다음에 나갈 수 있는 시각)를 잠금 없이 먼저 예약한 뒤 그때까지 기다리므로, 동시에 불러도
    요청은 예약한 순서대로 간격을 두고 나간다. 이벤트 루프에 묶이는 asyncio.Lock 을 쓰지 않는다.
    기다리다 취소되면, 그 뒤로 예약한 차례가 없을 때에만 차례를 돌려준다(뒤 차례들을 당기지는 않는다).
    """

    def __init__(self, interval: float = _MIN_INTERVAL) -> None:
        self._interval = interval
        self._next_allowed: float | None = None

    async def wait_turn(self) -> None:
        now = _monotonic()
        start = now if self._next_allowed is None else max(now, self._next_allowed)
        self._next_allowed = start + self._interval
        if start > now:
            try:
                await asyncio.sleep(start - now)
            except asyncio.CancelledError:
                if self._next_allowed == start + self._interval:
                    self._next_allowed = start
                raise


_GATE = RequestGate()
# 주소 → (결과, 저장 시각). 가장 오래 묻지 않은 주소가 맨 앞에 온다.
_search_cache: OrderedDict[str, tuple[GeocodeResult, float]] = OrderedDict()
# 주소 → 진행 중인 검색. 같은 주소를 동시에 물으면 이 검색 하나를 함께 기다린다.
_in_flight: dict[str, asyncio.Task[GeocodeResult]] = {}


def _cached_search(key: str) -> GeocodeResult | None:
    entry = _search_cache.get(key)
    if entry is None:
        return None
    result, stored_at = entry
    ttl = _SEARCH_FOUND_TTL if result != _NOT_FOUND else _SEARCH_MISS_TTL
    if _monotonic() - stored_at >= ttl:
        del _search_cache[key]
        return None
    _search_cache.move_to_end(key)
    return result


def _remember_search(key: str, result: GeocodeResult) -> None:
    _search_cache[key] = (result, _monotonic())
    _search_cache.move_to_end(key)
    while len(_search_cache) > _SEARCH_CACHE_SIZE:
        _search_cache.popitem(last=False)


async def search_address(hass: HomeAssistant, address: str, api_key: str | None = None) -> GeocodeResult:
    """한국어 주소를 (위도, 경도, 표시 이름)으로 바꾼다. 찾지 못하거나 실패하면 (None, None, None).

    찾은 주소와 찾지 못한 주소(빈 목록)는 기억하고, 연결 오류 같은 실패는 기억하지 않는다.
    api_key: 설치 ID 를 읽지 못할 때 User-Agent 를 정하는 데만 쓴다 (좌표의 주소 조회와 같은 규칙).
    """
    key = address.strip()
    cached = _cached_search(key)
    if cached is not None:
        return cached
    task = _in_flight.get(key)
    if task is None:
        task = _in_flight[key] = asyncio.ensure_future(_search_and_remember(hass, key, api_key))
    # 기다리던 쪽이 취소돼도 함께 기다리는 다른 쪽을 위해 검색 자체는 끝까지 진행한다.
    return await asyncio.shield(task)


async def _search_and_remember(hass: HomeAssistant, key: str, api_key: str | None) -> GeocodeResult:
    try:
        result = await _request_search(hass, key, api_key)
    except Exception as err:  # noqa: BLE001 - 어떤 실패든 "찾지 못함"으로 돌려준다
        _LOGGER.error("주소 지오코딩 실패 (%s): %s", key, err)
        return _NOT_FOUND
    finally:
        _in_flight.pop(key, None)
    _remember_search(key, result)
    return result


async def _request_search(hass: HomeAssistant, address: str, api_key: str | None) -> GeocodeResult:
    """주소 검색 요청 한 번. 결과가 없으면 _NOT_FOUND, 요청·해석에 실패하면 예외."""
    headers = request_headers(await user_agent(hass, api_key))  # 차례를 받기 전에 만들어 차례와 요청 시각을 맞춘다
    await _GATE.wait_turn()
    async with async_get_clientsession(hass).get(
        f"{NOMINATIM_URL}/search",
        params={"q": address, "format": "json", "limit": 1, "countrycodes": "kr", "addressdetails": "1"},
        headers=headers,
        timeout=aiohttp.ClientTimeout(total=_SEARCH_TIMEOUT),
    ) as resp:
        results = await resp.json(content_type=None)
    if not results:
        return _NOT_FOUND
    first = results[0]
    return float(first["lat"]), float(first["lon"]), first.get("display_name")


async def reverse_address(
    fetch: Callable[..., Awaitable[dict | None]], user_agent: str, lat: float, lon: float
) -> tuple[str, bool]:
    """좌표의 주소를 찾는다. 반환: (주소 또는 좌표 문자열, 주소를 찾았는지).

    fetch: 재시도·제한 시간을 맡는 요청 함수(KMAWeatherAPI._fetch). 실패하면 None 또는 {"_http_error": ...}.
    호출 간격은 첫 요청에만 적용한다. fetch 의 재시도는 3초(429·5xx는 10초) 뒤에 한 번이라 1초 간격을 넘는다.
    """
    await _GATE.wait_turn()
    try:
        data = await fetch(
            f"{NOMINATIM_URL}/reverse",
            params={"format": "json", "lat": lat, "lon": lon, "zoom": 16},
            headers=request_headers(user_agent),
            timeout=_REVERSE_TIMEOUT,
        )
        if data and "_http_error" not in data:
            parts = data.get("address", {})
            address = " ".join(p for p in (
                parts.get("city", parts.get("province", "")),
                parts.get("borough", parts.get("county", "")),
                parts.get("suburb", parts.get("village", "")),
            ) if p).strip()
            if address:
                return address, True
    except Exception as err:  # noqa: BLE001 - 어떤 실패든 좌표 문자열로 대신한다
        _LOGGER.debug("주소 역지오코딩 실패 (좌표로 대체): %s", err)
    return f"{lat:.4f}, {lon:.4f}", False
