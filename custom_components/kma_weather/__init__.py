"""Initialize the KMA Weather integration."""
import logging
import asyncio
import zlib
from datetime import datetime, timedelta, date, time as dt_time

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CoreState, HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from zoneinfo import ZoneInfo

from . import geocoding
from .const import DOMAIN, CONF_API_KEY, CONF_PREFIX, entry_unique_id, is_korean_coord_strict
from .coordinator import KMAWeatherUpdateCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS = ["sensor", "weather", "button"]

SERVICE_GET_ASTRONOMICAL_INFO = "get_astronomical_info"

_KST = ZoneInfo("Asia/Seoul")
_MAX_DAYS_AHEAD = 4

# time 필드: 선택 입력, HH:MM 문자열 (초는 입력할 수 없음)
_SERVICE_SCHEMA = vol.Schema({
    vol.Required("address"): str,
    vol.Required("date"): cv.date,
    vol.Optional("time"): str,
})


def _parse_time_str(time_str: str) -> dt_time:
    """HH:MM 문자열을 time 객체로 변환한다."""
    if not time_str:
        raise HomeAssistantError(
            "시각을 입력해주세요. 올바른 형식은 HH:MM 입니다.  예) 09:00  /  21:30"
        )
    try:
        return datetime.strptime(time_str.strip(), "%H:%M").time()
    except ValueError:
        raise HomeAssistantError(
            f"시각 형식이 올바르지 않습니다: '{time_str}'\n"
            "올바른 형식은 HH:MM 입니다.  예) 09:00  /  21:30"
        )


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """이전 버전 항목을 옮긴다. 1 → 2: 고유 ID 의 API 키 원문을 키 해시로 바꾼다 (엔티티·기기는 항목 ID 기준이라 그대로)."""
    if entry.version > 2:
        return False  # 더 새 버전에서 만든 항목은 이 버전이 다룰 수 없다
    if entry.version == 1:
        api_key, prefix = entry.data.get(CONF_API_KEY), entry.data.get(CONF_PREFIX)
        if not api_key or not prefix:
            _LOGGER.error("통합 항목 '%s' 을 옮기지 못했습니다: API 키 또는 접두사가 없어 고유 ID 를 만들 수 없습니다. "
                          "항목을 지우고 다시 추가해 주세요.", entry.title)
            return False
        unique_id = entry_unique_id(api_key, prefix)
        if any(other.unique_id == unique_id for other in hass.config_entries.async_entries(DOMAIN)
               if other.entry_id != entry.entry_id):
            _LOGGER.error("통합 항목 '%s' 을 옮기지 못했습니다: 같은 API 키·접두사로 만든 항목이 이미 있어 같은 고유 ID 가 됩니다. "
                          "겹치는 항목 하나를 지워 주세요.", entry.title)
            return False
        hass.config_entries.async_update_entry(entry, unique_id=unique_id, version=2)
        _LOGGER.debug("[%s] 통합 항목을 버전 2 로 옮겼습니다 (고유 ID 를 키 해시로 변경)", prefix)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up KMA Weather from a config entry."""
    hass.data.setdefault(DOMAIN, {})
    coordinator = KMAWeatherUpdateCoordinator(hass, entry)
    # 옵션(위치 엔티티·pause_zones·적용일·만료일)을 저장하면 다시 읽어 바로 반영한다.
    # 설정이 중간에 실패해도 Home Assistant 가 등록을 함께 풀어 준다.
    entry.async_on_unload(entry.add_update_listener(_async_reload_entry))

    # 재로드(다시 읽어오기) 시 첫 갱신 이유 표시
    coordinator._update_reason = "다시 읽어오기"

    # HA 가 시작하는 중에는 여러 항목이 한꺼번에 API 를 호출해 429 오류가 나지 않도록 항목마다 정한 10~30초를 기다린다.
    # 실행 중에 다시 읽을 때(옵션 저장 등)는 한 항목뿐이므로 기다리지 않는다.
    if hass.state is not CoreState.running:
        delay = 10 + (zlib.adler32(str(entry.entry_id).encode()) % 21)
        _LOGGER.debug("[%s] 부하 분산을 위해 %d초 후 첫 데이터를 가져옵니다.", entry.data.get(CONF_PREFIX, "kma"), delay)
        await asyncio.sleep(delay)

    await coordinator.async_config_entry_first_refresh()
    await coordinator.async_setup()

    hass.data[DOMAIN][entry.entry_id] = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    if not hass.services.has_service(DOMAIN, SERVICE_GET_ASTRONOMICAL_INFO):
        hass.services.async_register(
            DOMAIN,
            SERVICE_GET_ASTRONOMICAL_INFO,
            _handle_get_astronomical_info,
            schema=_SERVICE_SCHEMA,
            supports_response=SupportsResponse.ONLY,
        )

    return True


async def _async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """옵션이 바뀌면 통합 항목을 다시 읽는다."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    coordinator = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if coordinator:
        coordinator.async_teardown()
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id)
    if not hass.data.get(DOMAIN):
        hass.services.async_remove(DOMAIN, SERVICE_GET_ASTRONOMICAL_INFO)
    return unload_ok


def _loaded_coordinators(hass: HomeAssistant) -> list[KMAWeatherUpdateCoordinator]:
    """불러온 통합 항목의 coordinator 들, 설정 순서(config entry 순서)대로.

    hass.data 의 순서는 재로드 등으로 바뀔 수 있어 쓰지 않는다. 설정 목록에 없는 항목은 뺀다.
    """
    loaded = hass.data.get(DOMAIN, {})
    return [loaded[entry.entry_id] for entry in hass.config_entries.async_entries(DOMAIN)
            if entry.entry_id in loaded]


def _pick_astronomy_coordinator(hass: HomeAssistant) -> KMAWeatherUpdateCoordinator:
    """천문 계산에 쓸 coordinator 를 고른다.

    통합 항목이 여러 개면 설정 순서대로 보면서 skyfield 가 준비된 첫 항목을 쓴다.
    불러온 항목이 없거나 설정 목록에 없는 것뿐이면 "등록되지 않음"으로 안내한다.
    """
    candidates = _loaded_coordinators(hass)
    if not candidates:
        raise HomeAssistantError(
            "KMA Weather 통합 구성요소가 등록되지 않았습니다.\n"
            "설정 > 기기 및 서비스에서 KMA Weather를 먼저 추가해주세요."
        )
    for coordinator in candidates:
        if coordinator.astronomy_ready:
            return coordinator
    raise HomeAssistantError(
        "천문 계산 라이브러리(skyfield)가 아직 준비되지 않았습니다.\n"
        "HA 재시작 후 잠시 기다린 다음 다시 시도해주세요."
    )


async def _handle_get_astronomical_info(call: ServiceCall) -> dict:
    """
    HA 액션: 주소·날짜·(선택) 시각으로 천문 관측 정보를 반환한다.

    입력 파라미터:
      address (str) : 한국 읍면동 주소  예) "경기도 화성시 동탄면"
      date    (date): 조회 날짜, 오늘~오늘+4일 이내
      time    (str) : 조회 시각 HH:MM (선택, 기본값: 현재 시각)

    반환 필드:
      address, resolved_address, date, time, latitude, longitude,
      sunrise, sunset, dawn, dusk, astro_dawn, astro_dusk,
      moonrise, moonset,
      observation_condition, observation_attrs
    """
    hass: HomeAssistant = call.hass
    raw_address: str = call.data.get("address", "").strip()
    target_date: date | None = call.data.get("date")
    if target_date is None:
        raise HomeAssistantError("날짜를 입력해주세요.")
    time_str: str | None = call.data.get("time")

    now_kst = datetime.now(_KST)
    today = now_kst.date()
    max_date = today + timedelta(days=_MAX_DAYS_AHEAD)

    # ── 1. 주소 공백 ──────────────────────────────────────────────────────
    if not raw_address:
        raise HomeAssistantError(
            "주소를 입력해주세요.\n"
            "예) 경기도 화성시 동탄면  /  서울특별시 종로구 청운효자동"
        )

    # ── 2. 날짜 범위 ──────────────────────────────────────────────────────
    if target_date < today:
        raise HomeAssistantError(
            f"과거 날짜는 조회할 수 없습니다.\n"
            f"입력한 날짜: {target_date}\n"
            f"조회 가능 범위: {today} ~ {max_date}  (오늘부터 4일 이내)"
        )
    if target_date > max_date:
        raise HomeAssistantError(
            f"4일 이후 날짜는 조회할 수 없습니다.\n"
            f"입력한 날짜: {target_date}\n"
            f"조회 가능 범위: {today} ~ {max_date}  (오늘부터 4일 이내)"
        )

    # ── 3. 시각 파싱 ──────────────────────────────────────────────────────
    if time_str:
        target_time = _parse_time_str(time_str)
    else:
        target_time = now_kst.time().replace(second=0, microsecond=0)

    # ── 4. 주소 → 위경도 ──────────────────────────────────────────────────
    lat, lon, display_name = await geocoding.search_address(hass, raw_address)

    if lat is None:
        raise HomeAssistantError(
            f"주소를 찾을 수 없습니다: '{raw_address}'\n\n"
            "확인사항:\n"
            "• 시/군/구 + 읍/면/동까지 포함해서 입력해주세요\n"
            "  예) 경기도 화성시 동탄면  /  서울 종로구 청운효자동\n"
            "• 오타가 없는지 확인해주세요\n"
            "• 행정동 이름이 다를 경우 법정동 이름으로 시도해보세요"
        )

    # ── 5. 한국 영역 밖 좌표 ──────────────────────────────────────────────
    if not is_korean_coord_strict(lat, lon):
        raise HomeAssistantError(
            f"입력한 주소가 한국 영역 밖의 좌표로 변환됐습니다: '{raw_address}'\n"
            f"변환된 좌표: 위도 {lat:.4f}, 경도 {lon:.4f}\n"
            "한국 내 주소인지 확인해주세요."
        )

    # ── 6~7. KMA Weather 통합 확인 + skyfield 준비된 항목 선택 ───────────────
    coordinator = _pick_astronomy_coordinator(hass)

    # ── 8. 천문 계산 + 단기예보 기반 관측 조건 평가 ────────────────────────
    # eval_dt: 사용자가 지정한 시각 기준으로 관측 조건 평가
    eval_dt = datetime.combine(target_date, target_time).replace(tzinfo=_KST)
    # 액션 실행으로 인한 API 호출임을 카운터에 표시
    coordinator._inject_counter("액션")
    astro = await coordinator.calc_astronomical_for_date(lat, lon, target_date, eval_dt)
    if "error" in astro:
        raise HomeAssistantError(
            f"천문 계산 중 오류가 발생했습니다: {astro['error']}\n"
            "잠시 후 다시 시도해주세요."
        )

    return {
        "address":           raw_address,
        "resolved_address":  display_name or raw_address,
        "date":              str(target_date),
        "time":              target_time.strftime("%H:%M"),
        "latitude":          round(lat, 4),
        "longitude":         round(lon, 4),
        "sunrise":           astro.get("sunrise"),
        "sunset":            astro.get("sunset"),
        "dawn":              astro.get("dawn"),
        "dusk":              astro.get("dusk"),
        "astro_dawn":        astro.get("astro_dawn"),
        "astro_dusk":        astro.get("astro_dusk"),
        "moonrise":          astro.get("moonrise"),
        "moonset":           astro.get("moonset"),
        "observation_condition": astro.get("observation_condition"),
        "observation_attrs":     astro.get("observation_attrs"),
        # 관측 조건 평가에 현지 날씨가 반영됐는지 여부
        # "날씨+천문": 단기예보 조회 성공, 날씨 반영
        # "천문만":    단기예보 미승인 또는 조회 실패, 달 조명율+달 고도+태양고도만 사용
        "weather_source":        astro.get("weather_source"),
        "weather_condition":     astro.get("weather_condition"),  # 반영된 날씨 (미반영이면 "API 조회 불가")
    }
