import logging
import asyncio
import zlib
from datetime import datetime, timedelta, timezone
from homeassistant.core import callback
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_change,
)
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from .api_counter import ApiCallCounterMixin
from .api_kma import KMAWeatherAPI
from .area_codes import AreaCodeMixin, ensure_area_data_loaded
from .astronomy import AstronomyMixin
from .const import (
    DOMAIN, CONF_API_KEY, CONF_LOCATION_ENTITY, CONF_PREFIX,
    haversine, is_korean_coord_loose, is_mobile_entity, location_entity, safe_float as _safe_float,
)

_LOGGER = logging.getLogger(__name__)

# ── pause_zones 이탈 시 갱신 ────────────────────────────────────────────────
# 존을 벗어난 직후 오래된(존 안에서 멈춘) 데이터를 보지 않도록 한 번 갱신한다.
_EXIT_WAIT = timedelta(minutes=5)   # 위치 흔들림 방지 대기
_SCHEDULED_MINUTE = 15              # 정기 업데이트 시각(매시 :15)
_MID_CACHE_MAX_AGE = timedelta(days=3)  # 이보다 오래된 저장 중기예보는 복구하지 않음

# 정기 업데이트(:15)에서 여러 기기가 한꺼번에 API 를 부르지 않도록 항목 ID 로 정한 10~30초를 기다린다
_SCHEDULED_DELAY_MIN = 10
_SCHEDULED_DELAY_SPAN = 21


# 저장한 측정소코드를 구한 규칙의 번호. 2: 시/도를 역지오코딩 province(없으면 city)로 정함 (점검 이슈 #101)
_STATION_CODE_RULE = 2

# 관측 조건 판단에 쓰는 현재 날씨 값
_OBSERVATION_WEATHER_KEYS = ("current_condition", "current_condition_kor", "WSD")


def _warning_to_show(received: str | None, previous: str | None) -> str | None:
    """보여 줄 특보: 받았으면 그 값, 확인하지 못했으면(None) 발효 중이던 특보는 해제를 확인할 때까지 남기고
    직전 '특보없음'은 확인하지 못한 것(None)으로 바꾼다. 특보는 안전 정보라 놓치지 않는 쪽을 택한다."""
    if received is not None:
        return received
    return None if previous == "특보없음" else previous


def _store_key(entry, target_entity: str) -> str:
    """저장소 키에 쓰는 위치 엔티티 부분. 위치 엔티티가 비어 있으면 항목 ID 를 쓴다."""
    return target_entity.replace(".", "_") if target_entity else entry.entry_id


class KMAWeatherUpdateCoordinator(AstronomyMixin, AreaCodeMixin, ApiCallCounterMixin, DataUpdateCoordinator):
    def __init__(self, hass, entry):
        super().__init__(hass, _LOGGER, name=DOMAIN, update_interval=None)
        self.entry = entry
        self.api = KMAWeatherAPI(
            session=async_get_clientsession(hass),
            api_key=entry.data.get(CONF_API_KEY),
            hass=hass,
        )
        self._last_lat = self._last_lon = None
        self._daily_date = self._daily_max_temp = self._daily_min_temp = None
        self._wf_am_today = self._wf_pm_today = None
        self._cached_data = None
        self._unsub_timer = None
        self._update_lock = asyncio.Lock()

        # pause_zones 이탈 갱신 상태
        self._unsub_location = None           # 위치 센서 상태 변화 구독 해제
        self._unsub_exit_wait = None          # 이탈 후 5분 대기 타이머 해제
        self._in_pause_zone_state = False     # 마지막으로 확인한 존 안/밖
        self._exit_detected_at: datetime | None = None
        self._last_update_ok_at: datetime | None = None   # 마지막 API 갱신 성공 시각
        # 갱신 실패 표시: 지금 실패 중인지(다음 성공 때 풀림)와 마지막 실패 시각(기록으로 남음)
        self.update_failed: bool = False
        self.last_update_failed_at: datetime | None = None
        # 미신청/중지가 감지된 핵심 API 이름("단기예보"/"중기예보"). 정상 갱신으로만 풀린다.
        # 실패·일시정지로 끝난 갱신은 API 상태를 알려 주지 않으므로 표시를 그대로 둔다.
        self.stopped_api: str | None = None
        self._scheduled_pending = False       # :15 정기 업데이트가 시작되어 진행 중

        self._init_area_codes()

        self._sun_times: dict = {}
        self._init_skyfield(hass)

        # 저장소 키: 승인 API 목록은 API 키에 딸린 것이라 처음 설정한 위치 엔티티 기준으로 이어 쓰고,
        # 위치에 딸린 일 기온·측정소·중기예보는 지금 쓰는 위치 엔티티(location_entity) 기준으로 따로 쓴다.
        # 옵션으로 위치를 바꾸지 않았으면 두 키는 같다(이전 버전과 같은 키). 위치를 바꾸면 그 위치의 저장본으로 새로 시작하고,
        # 이전 위치의 저장본은 남겨 두었다가 되돌리면 다시 쓴다(일 기온은 같은 날짜, 중기예보는 3일 이내일 때만 복구).
        entry_key = _store_key(entry, entry.data.get(CONF_LOCATION_ENTITY, "default_location"))
        location_changed = location_entity(entry) != (entry.data.get(CONF_LOCATION_ENTITY) or "")
        location_key = _store_key(entry, location_entity(entry)) if location_changed else entry_key
        self._store = Store(hass, version=1, key=f"{DOMAIN}_{location_key}_daily_temp")
        self._store_loaded = False

        self._init_api_counter(hass)   # self.api 가 만들어진 뒤에만 호출할 수 있다

        self._approved_store = Store(hass, version=1, key=f"{DOMAIN}_{entry_key}_approved_apis")
        self._approved_store_loaded = False

        self._station_store = Store(hass, version=1, key=f"{DOMAIN}_{location_key}_station_cache")
        self._station_store_loaded = False

        # 중기예보는 하루 1회(18시)만 발표되고 발표 직후 한동안은 조회가 비므로,
        # 재시작해도 직전 발표를 이어받도록 저장해 둔다.
        self._mid_store = Store(hass, version=1, key=f"{DOMAIN}_{location_key}_mid_cache")
        self._mid_store_loaded = False
        self._mid_saved_tm_fc: str | None = None  # 마지막으로 저장소에 쓴 발표 시각 (같은 발표는 다시 쓰지 않음)

        # 첫 업데이트(재시작)는 pause_zones를 무시하고 항상 데이터를 가져옴
        self._update_reason = "재시작"



    def _now(self) -> datetime:
        return datetime.now(self.api.tz)

    def _pause_zones_apply(self) -> bool:
        """pause_zones는 모바일 기기(device_tracker/person)에만 적용된다."""
        return bool(
            is_mobile_entity(location_entity(self.entry))
            and self.entry.options.get("pause_zones", [])
        )

    async def async_setup(self) -> None:
        self._unsub_timer = async_track_time_change(
            self.hass, self._async_scheduled_update, minute=_SCHEDULED_MINUTE, second=0
        )

        if self._pause_zones_apply():
            # 위치를 찾지 못하면 존 밖으로 둔다. 위치 구독은 만들어 두어 위치가 들어오면 평소처럼 판정한다.
            lat, lon = self._resolve_location()
            self._in_pause_zone_state = lat is not None and self._in_pause_zone(lat, lon)
            self._unsub_location = async_track_state_change_event(
                self.hass, [location_entity(self.entry)], self._handle_location_change
            )

    def _scheduled_delay(self) -> int:
        """정기 업데이트 시작 전 대기 시간(초): 항목 ID 로 정해져 기기마다 고정된 10~30초."""
        return _SCHEDULED_DELAY_MIN + zlib.adler32(str(self.entry.entry_id).encode()) % _SCHEDULED_DELAY_SPAN

    async def _async_scheduled_update(self, now) -> None:
        self._scheduled_pending = True
        try:
            delay = self._scheduled_delay()
            _LOGGER.debug("[%s] 동시 호출 방지를 위해 %d초 후 업데이트를 시작합니다.", self.entry.data.get(CONF_PREFIX, "kma"), delay)
            await asyncio.sleep(delay)
            await self.async_refresh()
        finally:
            self._scheduled_pending = False

    def async_teardown(self) -> None:
        for attr in ("_unsub_timer", "_unsub_location", "_unsub_exit_wait"):
            unsub = getattr(self, attr)
            if unsub:
                unsub()
                setattr(self, attr, None)

    # ── pause_zones 이탈 시 갱신 ────────────────────────────────────────────
    @callback
    def _handle_location_change(self, event) -> None:
        """위치 센서가 바뀔 때 존 안→밖 전환만 골라 5분 대기를 예약한다."""
        lat, lon = self._resolve_location()
        if lat is None:
            return
        in_zone = self._in_pause_zone(lat, lon)
        was_in_zone, self._in_pause_zone_state = self._in_pause_zone_state, in_zone

        if in_zone:
            self._cancel_exit_wait()
        elif was_in_zone:
            self._cancel_exit_wait()
            self._exit_detected_at = self._now()
            self._unsub_exit_wait = async_call_later(
                self.hass, _EXIT_WAIT, self._async_check_after_exit
            )
            _LOGGER.debug("pause_zones 이탈 감지 → %s 후 판정", _EXIT_WAIT)

    def _cancel_exit_wait(self) -> None:
        if self._unsub_exit_wait:
            self._unsub_exit_wait()
            self._unsub_exit_wait = None

    async def _async_check_after_exit(self, _now) -> None:
        """이탈 후 5분 뒤, 아직 존 밖이고 :15 정기 업데이트가 대신해주지 못할 때만 갱신한다."""
        self._unsub_exit_wait = None
        lat, lon = self._resolve_location()
        if lat is None or self._in_pause_zone(lat, lon):
            return
        if self._scheduled_pending or self._update_lock.locked():
            _LOGGER.debug("pause_zones 이탈 갱신 생략: 정기 업데이트 진행 중")
            return
        if self._exit_detected_at and self._last_update_ok_at \
                and self._last_update_ok_at >= self._exit_detected_at:
            _LOGGER.debug("pause_zones 이탈 갱신 생략: 이탈 이후 이미 갱신됨")
            return
        if self._now().minute < _SCHEDULED_MINUTE:
            _LOGGER.debug("pause_zones 이탈 갱신 생략: :%02d 정기 업데이트에 맡김", _SCHEDULED_MINUTE)
            return
        self._update_reason = "존 이탈"
        await self.async_refresh()

    async def _restore_approved_apis(self) -> None:
        if self._approved_store_loaded:
            return
        try:
            stored = await self._approved_store.async_load()
            if stored and isinstance(stored.get("approved"), list):
                for key in stored["approved"]:
                    self.api._approved_apis.add(key)
                    self.api._pending_apis.discard(key)
                _LOGGER.debug("승인 API 복구: %s", self.api._approved_apis)
        except Exception as e:
            _LOGGER.debug("승인 API 복구 실패 (무시): %s", e)
        self._approved_store_loaded = True

    async def _save_approved_apis(self) -> None:
        try:
            await self._approved_store.async_save({
                "approved": list(self.api._approved_apis)
            })
        except Exception as e:
            _LOGGER.debug("승인 API 저장 실패 (무시): %s", e)

    async def _restore_daily_temps(self):
        if self._store_loaded:
            return
        stored = await self._store.async_load()
        if stored:
            tz = getattr(self.api, "tz", timezone(timedelta(hours=9)))
            now = datetime.now(tz)
            if stored.get("date") == now.strftime("%Y%m%d"):
                try:
                    self._daily_date = now.date()
                    self._daily_max_temp = float(stored.get("max"))
                    self._daily_min_temp = float(stored.get("min"))
                    self._wf_am_today = stored.get("wf_am")
                    self._wf_pm_today = stored.get("wf_pm")
                    _LOGGER.info("✅ 저장소 데이터 복구 성공")
                except Exception as e:
                    _LOGGER.debug("저장소 데이터 복구 실패 (무시): %s", e)
        self._store_loaded = True

    async def _save_daily_temps(self):
        if self._daily_date:
            await self._store.async_save({
                "date": self._daily_date.strftime("%Y%m%d"),
                "min": self._daily_min_temp,
                "max": self._daily_max_temp,
                "wf_am": self._wf_am_today,
                "wf_pm": self._wf_pm_today,
            })

    async def _restore_station_cache(self):
        """
        재시작 시 에어코리아 측정소 캐시를 복구한다.
        날짜와 무관하게(위치가 안 바뀌었으면 측정소도 그대로이므로) 항상 복구를 시도한다.
        이게 없으면 재시작마다 getNearbyMsrstnList API를 다시 호출하게 되어
        '에어코리아_측정소' 호출 카운터가 실제 위치 이동 없이도 계속 쌓이는 문제가 있었다.
        """
        if self._station_store_loaded:
            return
        try:
            stored = await self._station_store.async_load()
            if stored and stored.get("station"):
                self.api._cached_station = stored.get("station")
                # 측정소코드는 지금 규칙(시/도 = 역지오코딩 province)으로 구한 것만 쓴다.
                # 예전 저장본(규칙 표시 없음)은 버리고 다음 갱신에서 다시 구한다.
                if stored.get("code_rule") == _STATION_CODE_RULE:
                    self.api._cached_station_code = stored.get("station_code")
                self.api._cached_station_lat = stored.get("lat")
                self.api._cached_station_lon = stored.get("lon")
                _LOGGER.debug(
                    "에어코리아 측정소 캐시 복구: %s (%.4f, %.4f)",
                    self.api._cached_station,
                    self.api._cached_station_lat or 0.0,
                    self.api._cached_station_lon or 0.0,
                )
        except Exception as e:
            _LOGGER.debug("측정소 캐시 복구 실패 (무시): %s", e)
        self._station_store_loaded = True

    async def _save_station_cache(self):
        if self.api._cached_station:
            try:
                await self._station_store.async_save({
                    "station": self.api._cached_station,
                    "station_code": self.api._cached_station_code,
                    "lat": self.api._cached_station_lat,
                    "lon": self.api._cached_station_lon,
                    "code_rule": _STATION_CODE_RULE,
                })
            except Exception as e:
                _LOGGER.debug("측정소 캐시 저장 실패 (무시): %s", e)

    async def _restore_mid_cache(self):
        """
        재시작 시 직전 중기예보 캐시를 복구한다. 새 발표가 올라오기 전(18~19시대)에 재시작해도
        먼 날짜 예보가 비지 않게 한다. 이미 새로 받은 캐시가 있거나 너무 오래된(>3일) 저장본은 쓰지 않는다.
        """
        if self._mid_store_loaded:
            return
        try:
            stored = await self._mid_store.async_load()
            if stored and stored.get("ta") and stored.get("land") and self.api._cache_mid_tm_fc_dt is None:
                tm_fc = datetime.strptime(stored["tm_fc"], "%Y%m%d%H%M").replace(tzinfo=self.api.tz)
                if datetime.now(self.api.tz) - tm_fc <= _MID_CACHE_MAX_AGE:
                    self.api._cache_mid_ta = stored["ta"]
                    self.api._cache_mid_land = stored["land"]
                    self.api._cache_mid_tm_fc_dt = tm_fc
                    self._mid_saved_tm_fc = stored["tm_fc"]
                    _LOGGER.debug("중기예보 캐시 복구: tmFc=%s", stored["tm_fc"])
        except Exception as e:
            _LOGGER.debug("중기예보 캐시 복구 실패 (무시): %s", e)
        self._mid_store_loaded = True

    async def _save_mid_cache(self):
        """받은 중기예보를 저장한다. 발표가 바뀐 때만 쓴다(하루 한 번 안팎)."""
        api = self.api
        if api._cache_mid_tm_fc_dt is None:
            return
        tm_fc = api._cache_mid_tm_fc_dt.strftime("%Y%m%d%H%M")
        if tm_fc == self._mid_saved_tm_fc:
            return
        try:
            await self._mid_store.async_save(
                {"tm_fc": tm_fc, "ta": api._cache_mid_ta, "land": api._cache_mid_land})
            self._mid_saved_tm_fc = tm_fc
        except Exception as e:
            _LOGGER.debug("중기예보 캐시 저장 실패 (무시): %s", e)

    async def _clear_mid_cache(self):
        """중기예보 캐시를 메모리와 저장소에서 함께 비운다 (API 미신청/중지 감지 시)."""
        self.api._cache_mid_ta = {}
        self.api._cache_mid_land = {}
        self.api._cache_mid_tm_fc_dt = None
        self._mid_saved_tm_fc = None
        try:
            await self._mid_store.async_save({})
        except Exception as e:
            _LOGGER.debug("중기예보 캐시 비우기 실패 (무시): %s", e)

    def _update_daily_temperatures(self, forecast_map: dict) -> bool:
        now = datetime.now(self.api.tz)
        today_str, today_date = now.strftime("%Y%m%d"), now.date()
        changed = False

        if self._daily_date != today_date:
            self._daily_date, self._daily_max_temp, self._daily_min_temp = today_date, None, None
            changed = True

        temps = []
        for t_str, s in forecast_map.get(today_str, {}).items():
            raw_tmp = s.get("TMP")
            if raw_tmp is None:
                continue
            parsed = _safe_float(raw_tmp)
            if parsed is None:
                _LOGGER.warning(
                    "TMP 파싱 실패(원본 데이터 이상): 날짜=%s 시각=%s 원본값=%r → 해당 슬롯 제외",
                    today_str, t_str, raw_tmp,
                )
                continue
            temps.append(parsed)
        if temps:
            n_min, n_max = min(temps), max(temps)
            if self._daily_min_temp is None or n_min < self._daily_min_temp:
                self._daily_min_temp, changed = n_min, True
            if self._daily_max_temp is None or n_max > self._daily_max_temp:
                self._daily_max_temp, changed = n_max, True
        return changed

    def _sync_today_forecast(self, weather: dict) -> None:
        today_t_max = self._daily_max_temp
        today_t_min = self._daily_min_temp
        wf_am_today = self._wf_am_today or weather.get("wf_am_today")
        wf_pm_today = self._wf_pm_today or weather.get("wf_pm_today")

        tmrw_t_max = weather.get("TMX_tomorrow")
        tmrw_t_min = weather.get("TMN_tomorrow")
        wf_am_tomorrow = weather.get("wf_am_tomorrow")
        wf_pm_tomorrow = weather.get("wf_pm_tomorrow")

        for entry in weather.get("forecast_daily", []):
            idx = entry.get("_day_index")
            if idx == 0:
                if today_t_max is not None: entry["native_temperature"] = today_t_max
                if today_t_min is not None: entry["native_templow"] = today_t_min
            elif idx == 1:
                if tmrw_t_max is not None: entry["native_temperature"] = tmrw_t_max
                if tmrw_t_min is not None: entry["native_templow"] = tmrw_t_min
                if wf_pm_tomorrow: entry["condition"] = self.api.kor_to_condition(wf_pm_tomorrow)

        for entry in weather.get("forecast_twice_daily", []):
            idx = entry.get("_day_index")
            is_am = entry.get("is_daytime", True)
            if idx == 0:
                if today_t_max is not None: entry["native_temperature"] = today_t_max
                if today_t_min is not None: entry["native_templow"] = today_t_min
                if is_am and wf_am_today: entry["condition"] = self.api.kor_to_condition(wf_am_today)
                elif not is_am and wf_pm_today: entry["condition"] = self.api.kor_to_condition(wf_pm_today)
            elif idx == 1:
                if tmrw_t_max is not None: entry["native_temperature"] = tmrw_t_max
                if tmrw_t_min is not None: entry["native_templow"] = tmrw_t_min
                if is_am and wf_am_tomorrow: entry["condition"] = self.api.kor_to_condition(wf_am_tomorrow)
                elif not is_am and wf_pm_tomorrow: entry["condition"] = self.api.kor_to_condition(wf_pm_tomorrow)

    def _in_pause_zone(self, lat: float, lon: float) -> bool:
        """현재 위치가 pause_zones로 지정한 존 중 하나의 반경 안인지 확인한다."""
        for zone_id in self.entry.options.get("pause_zones", []):
            zone_state = self.hass.states.get(zone_id)
            if not zone_state:
                _LOGGER.debug("pause_zones: '%s' 엔티티 없음 → 스킵", zone_id)
                continue
            try:
                z_lat = float(zone_state.attributes["latitude"])
                z_lon = float(zone_state.attributes["longitude"])
                z_rad = float(zone_state.attributes.get("radius", 100)) / 1000  # m → km
            except (KeyError, TypeError, ValueError):
                _LOGGER.debug("pause_zones: '%s' 속성 오류 → 스킵", zone_id)
                continue
            dist = haversine(lat, lon, z_lat, z_lon)
            if dist <= z_rad:
                _LOGGER.debug(
                    "pause_zones: '%s' 반경 %.0fm 안 (%.0fm 거리) → 폴링 중단",
                    zone_id, z_rad * 1000, dist * 1000,
                )
                return True
        return False

    def _fallback_data(self) -> dict:
        """갱신하지 못했을 때 돌려줄 데이터: 받아 둔 것이 있으면 그것, 없으면 빈 기본 구조 (data 는 항상 사전)."""
        return self._cached_data or {"weather": {}, "air": {}}

    def _failed_update(self) -> dict:
        """갱신 실패를 기록하고, 대신 보여 줄 데이터(_fallback_data)를 돌려준다."""
        self.update_failed = True
        self.last_update_failed_at = self._now()
        return self._fallback_data()

    def _add_update_info(
        self, weather: dict, lat: float, lon: float, nx, ny, warn_area_code, observed: dict | None = None,
    ) -> None:
        """예보와 무관하게 갱신마다 채우는 값: 업데이트 시각·위치 진단값·천문(일출·달)·관측 조건.

        관측 조건은 날씨 값(현재 날씨·풍속)도 보므로 예보 값을 다 채운 뒤에 부른다.
        observed: 결과에는 넣지 않고 관측 조건 판단에만 쓸 날씨 값 (미신청 분기에서 사용).
        """
        weather.update({
            "last_updated": datetime.now(timezone.utc),
            "debug_nx": nx,
            "debug_ny": ny,
            "debug_lat": lat,
            "debug_lon": lon,
            "debug_warn_area_code": warn_area_code,
        })
        now = datetime.now(self.api.tz)
        weather.update(self._calc_sun_times(lat, lon, now))
        obs_cond, obs_attrs = self._eval_observation({**weather, **(observed or {})}, now, lat, lon)
        weather["observation_condition"] = obs_cond
        weather["observation_attrs"] = obs_attrs

    def _previous_warning(self, data: dict, warn_area_code: str | None) -> str | None:
        """직전에 보여 준 특보. 기상특보 API 가 중지(승인 목록에서 빠짐)됐으면 해제를 확인할 길이 없어 None,
        특보구역이 바뀌었으면 다른 지역의 특보라 None."""
        if "warning" not in self.api._approved_apis:
            return None
        weather = data.get("weather") or {}
        if weather.get("warning_area_code", warn_area_code) != warn_area_code:
            return None
        return weather.get("warning")

    def _failed_update_keeping_warning(self, new_data: dict, warn_area_code: str | None) -> dict:
        """단기예보를 받지 못한 갱신: 실패로 기록하되, 특보는 이번 조회 결과를 따른다(_warning_to_show).

        특보는 안전 정보라 직전 값을 계속 보여 주면 새로 발효된 특보를 놓친다.
        실패 표시와 업데이트 시각은 그대로 두고 특보 값만 바꾼다.
        """
        fallback = self._failed_update()
        prev = fallback.get("weather", {})
        warning = _warning_to_show(
            (new_data.get("weather") or {}).get("warning"), self._previous_warning(fallback, warn_area_code))
        if warning == prev.get("warning") and prev.get("warning_area_code", warn_area_code) == warn_area_code:
            return fallback
        updated = {**fallback, "weather": {**prev, "warning": warning, "warning_area_code": warn_area_code}}
        self._cached_data = updated
        return updated

    async def _save_stores(self) -> None:
        """승인 API·호출 수·측정소·중기예보 캐시를 저장한다.

        저장 함수들은 쓰기 실패를 로그만 남기고 넘기므로, 저장 실패는 갱신 실패로 보지 않는다.
        """
        await self._save_approved_apis()
        await self._save_api_calls()
        await self._save_station_cache()
        await self._save_mid_cache()

    # ── 메인 업데이트 ───────────────────────────────────────────────────────
    async def _async_update_data(self) -> dict:
        async with self._update_lock:
            try:
                await ensure_area_data_loaded(self.hass)
                await self._restore_approved_apis()
                await self._restore_daily_temps()
                await self._restore_api_calls()
                await self._restore_station_cache()
                await self._restore_mid_cache()

                # pause_zones 판단 전에 현재 이유를 먼저 저장
                _reason = getattr(self, "_update_reason", "자동 업데이트")

                self._inject_counter(_reason)
                self._update_reason = "자동 업데이트"

                curr_lat, curr_lon = self._resolve_location()
                if curr_lat is None:
                    return self._failed_update()

                # ── pause_zones: 지정 존 안에 있으면 폴링 중단 ─────────────
                # 자동 업데이트일 때만 적용
                # 재시작/수동 업데이트는 존 안에 있어도 항상 폴링 허용
                # device_tracker/person 기기에만 적용 (zone.* 기기는 무시)
                if _reason == "자동 업데이트" and self._pause_zones_apply():
                    self._in_pause_zone_state = self._in_pause_zone(curr_lat, curr_lon)
                    if self._in_pause_zone_state:
                        return self._fallback_data()

                nx, ny, reg_id_temp, reg_id_land, warn_area_code = self._resolve_area_codes(
                    curr_lat, curr_lon
                )

                pollen_area_no, pollen_area_name = await self.find_pollen_area(curr_lat, curr_lon)
                uv_area_no, uv_area_name = await self.find_uv_area(curr_lat, curr_lon)
                new_data = await self.api.fetch_data(
                    lat=curr_lat, lon=curr_lon,
                    nx=nx, ny=ny,
                    reg_id_temp=reg_id_temp, reg_id_land=reg_id_land,
                    warn_area_code=warn_area_code,
                    pollen_area_no=pollen_area_no,
                    pollen_area_name=pollen_area_name,
                    uv_area_no=uv_area_no,
                    uv_area_name=uv_area_name,
                )
                if not new_data:
                    return self._failed_update()

                # ── 단기/중기 미신청 감지 → 캐시 초기화 + 업데이트 중단 ──────
                short_unsub = new_data.get("_short_unsubscribed")
                mid_unsub   = new_data.get("_mid_unsubscribed")
                if short_unsub or mid_unsub:
                    which = "단기예보" if short_unsub else "중기예보"
                    _LOGGER.warning("핵심 API 미신청/중지 감지 [%s] → 캐시 초기화 및 업데이트 중단", which)
                    self.api._cache_forecast_map = {}
                    await self._clear_mid_cache()
                    self._daily_date = self._daily_max_temp = self._daily_min_temp = None
                    self._wf_am_today = self._wf_pm_today = None
                    self.stopped_api = which
                    # 예보 값은 비우되, API 신청이 필요 없는 천문·위치·업데이트 시간과 따로 승인된 특보는
                    # 이번 갱신 값으로 채운다. 다른 API 값(대기질·꽃가루·자외선)은 직전 것을 남긴다.
                    received = new_data.get("weather") or {}
                    prev = self._cached_data or {}
                    weather = {
                        "address": received.get("address"),
                        "warning": _warning_to_show(
                            received.get("warning"), self._previous_warning(prev, warn_area_code)),
                        "warning_area_code": warn_area_code,
                    }
                    # 관측 조건: 중기예보만 중지면 단기예보는 정상이라 이번 현재 날씨·풍속으로 판단한다(결과에는 넣지 않음).
                    # 단기예보가 중지면 현재 날씨를 알 수 없어 천문 정보만으로 판단한다(천문 액션의 "천문만"과 같음).
                    observed = {} if short_unsub else {k: received.get(k) for k in _OBSERVATION_WEATHER_KEYS}
                    self._add_update_info(weather, curr_lat, curr_lon, nx, ny, warn_area_code, observed)
                    # 중기예보만 중지된 갱신에서 단기예보도 받지 못했으면 갱신 실패다: 업데이트 시각은 직전 값을 남긴다.
                    short_failed = bool(new_data.get("_short_failed"))
                    if short_failed:
                        weather["last_updated"] = (prev.get("weather") or {}).get("last_updated")
                    stopped = {
                        "weather": weather,
                        "air": prev.get("air", {}),
                        "pollen": prev.get("pollen"),
                        "uv": prev.get("uv"),
                    }
                    self._cached_data = stopped
                    # 중지 판정(승인 목록에서 빠짐)과 호출 수를 남겨, 재시작 때 중지된 API 가 되살아나지 않게 한다.
                    await self._save_stores()
                    if short_failed:
                        self._failed_update()   # 실패 표시와 실패 시각만 기록한다 (돌려주는 데이터는 위의 stopped)
                    else:
                        self.update_failed = False   # 응답은 정상으로 왔다 (중지 상태는 API_중지_감지 속성으로 알린다)
                    self.async_update_listeners()
                    return stopped

                # ── 핵심 요청(단기예보) 실패 → 갱신 실패: 직전 값과 업데이트 시각을 그대로 둔다 ──
                if new_data.get("_short_failed"):
                    _LOGGER.warning("단기예보를 받지 못해 이번 갱신은 실패로 처리합니다 (직전 값 유지)")
                    # 이번 주기의 호출 수·새 승인·측정소·중기예보 캐시는 실패와 무관하게 남긴다.
                    await self._save_stores()
                    return self._failed_update_keeping_warning(new_data, warn_area_code)

                weather = new_data.setdefault("weather", {})
                # 특보만 확인하지 못한 갱신에서도 발효 중이던 특보는 남긴다 (self._cached_data 를 바꾸기 전에 읽는다).
                weather["warning"] = _warning_to_show(
                    weather.get("warning"), self._previous_warning(self._cached_data or {}, warn_area_code))
                weather["warning_area_code"] = warn_area_code

                if "raw_forecast" in new_data:
                    temp_changed = self._update_daily_temperatures(new_data["raw_forecast"])

                    # 오늘 오전/오후 요약은 업데이트 때마다 갱신한다 (정기·수동·재시작 모두).
                    # 12시 이후에는 이미 지난 오전 요약이 바뀌지 않도록 비어 있을 때만 채운다.
                    api_am = weather.get("wf_am_today")
                    api_pm = weather.get("wf_pm_today")
                    summary_changed = False

                    if datetime.now(self.api.tz).hour < 12:
                        if api_am: self._wf_am_today, summary_changed = api_am, True
                        if api_pm: self._wf_pm_today, summary_changed = api_pm, True
                    else:
                        if api_pm: self._wf_pm_today, summary_changed = api_pm, True
                        if self._wf_am_today is None and api_am:
                            self._wf_am_today, summary_changed = api_am, True

                    if temp_changed or summary_changed:
                        await self._save_daily_temps()

                weather.update({
                    "TMX_today": self._daily_max_temp,
                    "TMN_today": self._daily_min_temp,
                    "wf_am_today": self._wf_am_today,
                    "wf_pm_today": self._wf_pm_today,
                })

                self._sync_today_forecast(weather)

                _REALTIME_KEYS = (
                    "TMP", "REH", "WSD", "VEC", "VEC_KOR", "POP", "apparent_temp"
                )
                if self._cached_data:
                    prev_weather = self._cached_data.get("weather", {})
                    for _key in _REALTIME_KEYS:
                        if _key in weather and weather[_key] in (None, "-", ""):
                            prev_val = prev_weather.get(_key)
                            if prev_val not in (None, "-", ""):
                                weather[_key] = prev_val

                self._add_update_info(weather, curr_lat, curr_lon, nx, ny, warn_area_code)

                self._cached_data = new_data
                self._last_update_ok_at = self._now()
                self.stopped_api = None
                await self._save_stores()
                self.update_failed = False
                return new_data

            except Exception as exc:
                _LOGGER.error("업데이트 중 오류: %s", exc)
                return self._failed_update()

    # ── 천문 시각 계산 ──────────────────────────────────────────────────────

    # ── 위치 결정 ───────────────────────────────────────────────────────────
    def _resolve_location(self) -> tuple:
        entity_id = location_entity(self.entry)
        state = self.hass.states.get(entity_id) if entity_id else None
        if state:
            lat_attr = state.attributes.get("latitude")
            lon_attr = state.attributes.get("longitude")
            if lat_attr is not None and lon_attr is not None:
                try:
                    lat, lon = float(lat_attr), float(lon_attr)
                    if is_korean_coord_loose(lat, lon):
                        self._last_lat, self._last_lon = lat, lon
                        return lat, lon
                except Exception:
                    pass
        if self._last_lat is not None:
            return self._last_lat, self._last_lon
        try:
            lat, lon = float(self.hass.config.latitude), float(self.hass.config.longitude)
            if is_korean_coord_loose(lat, lon):
                return lat, lon
        except Exception:
            pass
        return None, None
