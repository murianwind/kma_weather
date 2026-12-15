"""천문 계산 (일출·일몰·박명·월령·월출입) — skyfield 기반.

KMAWeatherUpdateCoordinator 에 섞어 쓰는 믹스인이다. 호스트는 `self.api.tz` 와
`self._sf_ts`/`self._sf_eph`(`_init_skyfield()` 가 채움)를 사용한다.
"""
import logging
from datetime import datetime, timedelta

try:
    from skyfield.api import Loader as _SkyLoader, wgs84 as _wgs84
    from skyfield import almanac as _almanac
    SKYFIELD_OK = True
except ImportError:
    SKYFIELD_OK = False

from .const import convert_grid, safe_float as _safe_float

_LOGGER = logging.getLogger(__name__)

# skyfield 객체 전역 캐시 (프로세스당 1회 로드하여 테스트 속도 및 안정성 확보)
_SF_TS = None
_SF_EPH = None


def skyfield_data_dir(hass) -> str:
    """천체력(de440s.bsp)을 내려받아 두는 폴더 (테스트는 conftest 에서 이 함수를 바꿔 끼운다)."""
    return hass.config.config_dir + "/.skyfield"


class AstronomyMixin:
    def _init_skyfield(self, hass) -> None:
        """천체력을 백그라운드에서 읽어 오도록 예약한다 (skyfield 가 없으면 건너뜀)."""
        self._sf_eph = None
        self._sf_ts = None
        if SKYFIELD_OK:
            hass.async_create_task(self._async_init_skyfield(skyfield_data_dir(hass)))

    @property
    def astronomy_ready(self) -> bool:
        """천문 계산에 필요한 시간 척도와 천체력이 모두 읽혔는지."""
        return self._sf_ts is not None and self._sf_eph is not None

    async def _async_init_skyfield(self, sf_dir: str) -> None:
        import asyncio
        try:
            loop = asyncio.get_event_loop()
            await loop.run_in_executor(None, self._sync_init_skyfield, sf_dir)
        except Exception as e:
            _LOGGER.warning("skyfield 비동기 초기화 실패: %s", e)

    def _sync_init_skyfield(self, sf_dir: str) -> None:
        global _SF_TS, _SF_EPH
        if not SKYFIELD_OK:
            return
        if _SF_TS is not None and _SF_EPH is not None:
            self._sf_ts = _SF_TS
            self._sf_eph = _SF_EPH
            return
        try:
            import os as _os
            _os.makedirs(sf_dir, exist_ok=True)
            _loader = _SkyLoader(sf_dir)
            ts  = _loader.timescale()
            eph = _loader("de440s.bsp")
            _SF_TS, _SF_EPH = ts, eph
            self._sf_ts  = ts
            self._sf_eph = eph
            _LOGGER.debug("skyfield de440s.bsp 백그라운드 로드 완료")
        except Exception as e:
            _LOGGER.warning("skyfield 백그라운드 초기화 실패: %s", e)

    def _calc_sun_times(self, lat: float, lon: float, now: datetime) -> dict:
        today = now.date()

        if self._sf_eph is None or self._sf_ts is None:
            return self._sun_times or {}

        try:
            tz     = self.api.tz
            sf_loc = _wgs84.latlon(lat, lon)
            result = {}

            def _fmt(t: datetime) -> str:
                prefix = "오늘" if t.date() == today else "내일"
                return f"{prefix} {t.strftime('%H:%M')}"

            def _ts_range(dd):
                t0 = self._sf_ts.from_datetime(
                    datetime(dd.year, dd.month, dd.day, 0, 0, tzinfo=tz))
                t1 = self._sf_ts.from_datetime(
                    datetime(dd.year, dd.month, dd.day, 23, 59, tzinfo=tz))
                return t0, t1

            f_ss = _almanac.sunrise_sunset(self._sf_eph, sf_loc)
            for offset in (0, 1, 2):
                t0, t1 = _ts_range(today + timedelta(days=offset))
                for t, e in zip(*_almanac.find_discrete(t0, t1, f_ss)):
                    local_t = t.astimezone(tz)
                    if local_t > now:
                        if e and "sunrise" not in result:
                            result["sunrise"] = _fmt(local_t)
                        elif not e and "sunset" not in result:
                            result["sunset"] = _fmt(local_t)
                if "sunrise" in result and "sunset" in result:
                    break

            _TW_MAP = {(2,3):"dawn", (3,2):"dusk", (0,1):"astro_dawn", (1,0):"astro_dusk"}
            f_tw = _almanac.dark_twilight_day(self._sf_eph, sf_loc)
            for offset in (0, 1, 2):
                t0, t1 = _ts_range(today + timedelta(days=offset))
                times, events = _almanac.find_discrete(t0, t1, f_tw)
                prev_e = int(f_tw(t0))
                for t, cur_e in zip(times, events):
                    local_t = t.astimezone(tz)
                    if local_t > now:
                        key = _TW_MAP.get((prev_e, int(cur_e)))
                        if key and key not in result:
                            result[key] = _fmt(local_t)
                    prev_e = int(cur_e)
                if all(k in result for k in ("dawn", "dusk", "astro_dawn", "astro_dusk")):
                    break

            t_now = self._sf_ts.from_datetime(now)
            phase_deg = _almanac.moon_phase(self._sf_eph, t_now).degrees
            result["moon_phase"]        = self._moon_phase_name(phase_deg)
            result["moon_illumination"] = round(
                _almanac.fraction_illuminated(self._sf_eph, "moon", t_now) * 100)

            f_rs = _almanac.risings_and_settings(
                self._sf_eph, self._sf_eph["Moon"], sf_loc)
            next_rise = next_set = None
            for offset in (0, 1, 2):
                t0, t1 = _ts_range(today + timedelta(days=offset))
                for t, e in zip(*_almanac.find_discrete(t0, t1, f_rs)):
                    local_t = t.astimezone(tz)
                    if local_t > now:
                        if e and next_rise is None:
                            next_rise = local_t
                        elif not e and next_set is None:
                            next_set = local_t
                if next_rise and next_set:
                    break
            result["moonrise"] = _fmt(next_rise) if next_rise else None
            result["moonset"]  = _fmt(next_set)  if next_set  else None

            self._sun_times      = result
            _LOGGER.debug("천문 시각 갱신: %s (lat=%.4f, lon=%.4f)", today, lat, lon)

        except Exception as e:
            _LOGGER.warning("천문 시각 계산 실패: %s", e)
            result = self._sun_times

        return result

    @staticmethod
    def _moon_phase_name(deg: float) -> str:
        d = deg % 360
        if   d <  22.5: return "삭"
        elif d <  67.5: return "초승달"
        elif d < 112.5: return "상현달"
        elif d < 157.5: return "준상현달"
        elif d < 202.5: return "보름달"
        elif d < 247.5: return "준하현달"
        elif d < 292.5: return "하현달"
        elif d < 337.5: return "그믐달"
        return "삭"

    _OBS_ORDER = ["관측불가", "불량", "보통", "우수", "최우수"]

    def _eval_observation(
        self, weather: dict, now: "datetime", lat: float, lon: float
    ) -> "tuple[str, dict]":
        condition_eng = weather.get("current_condition", "")
        wsd           = weather.get("WSD")
        moon_phase    = weather.get("moon_phase", "")
        illum_raw     = weather.get("moon_illumination", None)
        condition_kor = weather.get("current_condition_kor") or None

        try:
            illum_int = int(illum_raw) if illum_raw is not None else None
        except (TypeError, ValueError):
            illum_int = None
        illum_str = f"{illum_int}%" if illum_int is not None else "-"

        moon_alt_str = "-"
        sun_is_up    = True
        moon_up      = False
        moon_alt_deg = None

        def _fallback_attrs(day_night: str = "-") -> dict:
            return {
                "풍속":    f"{wsd} m/s" if wsd is not None else "-",
                "달_조명율": illum_str,
                "달_고도":  "-",
                "은하수_고도": "-",
                "날씨":    condition_kor or "-",
                "주야간":  day_night,
                "달_위상": moon_phase,
                "판단사유": "-",
            }

        try:
            if self._sf_eph is None or self._sf_ts is None:
                return "분석불가", _fallback_attrs()

            sf_loc = _wgs84.latlon(lat, lon)
            t_now  = self._sf_ts.from_datetime(now)

            sun_astr = (self._sf_eph["Earth"] + sf_loc).at(t_now).observe(self._sf_eph["Sun"])
            sun_alt, _, _ = sun_astr.apparent().altaz()
            sun_is_up = sun_alt.degrees > -18

            moon_astr = (self._sf_eph["Earth"] + sf_loc).at(t_now).observe(self._sf_eph["Moon"])
            moon_alt, _, _ = moon_astr.apparent().altaz()
            moon_alt_deg = moon_alt.degrees
            moon_alt_str = f"{moon_alt_deg:.1f}°"
            moon_up = moon_alt_deg > 7.0

            from skyfield.api import Star as _Star
            _mw_center = _Star(ra_hours=(17 + 45/60 + 40.04/3600),
                               dec_degrees=-(29 + 0/60 + 28.1/3600))
            mw_astr = (self._sf_eph["Earth"] + sf_loc).at(t_now).observe(_mw_center)
            mw_alt, _, _ = mw_astr.apparent().altaz()
            mw_alt_deg = mw_alt.degrees
            mw_alt_str = f"{mw_alt_deg:.1f}°"

        except Exception:
            mw_alt_str = "-"
            return "분석불가", _fallback_attrs()

        day_night = "주간" if sun_is_up else "야간"

        _order = AstronomyMixin._OBS_ORDER

        if sun_is_up:
            cond_daytime = "관측불가"
        else:
            cond_daytime = "최우수"

        if condition_eng in {"rainy", "pouring", "snowy", "snowy-rainy", "cloudy"}:
            cond_weather = "관측불가"
        elif condition_eng == "partlycloudy":
            cond_weather = "불량"
        else:
            cond_weather = "최우수"

        if not moon_up or illum_int == 0:
            cond_moon = "최우수"
        elif illum_int is None:
            cond_moon = "최우수"
        elif illum_int <= 25:
            cond_moon = "우수"
        elif illum_int <= 50:
            cond_moon = "보통"
        elif illum_int <= 75:
            cond_moon = "불량"
        else:
            cond_moon = "관측불가"

        wsd_val = _safe_float(wsd)
        if wsd_val is None:
            cond_wind = None
        elif wsd_val < 1.5:
            cond_wind = "우수"
        elif wsd_val < 3.0:
            cond_wind = "최우수"
        elif wsd_val < 5.0:
            cond_wind = "보통"
        elif wsd_val < 8.0:
            cond_wind = "불량"
        else:
            cond_wind = "관측불가"

        all_conds = {
            "주야간":    cond_daytime,
            "날씨":      cond_weather,
            "달 조명율": cond_moon,
        }
        if cond_wind is not None:
            all_conds["풍속"] = cond_wind

        final_cond = min(all_conds.values(), key=lambda c: _order.index(c))
        final_idx  = _order.index(final_cond)

        reasons = [name for name, cond in all_conds.items()
                   if _order.index(cond) == final_idx]

        if cond_daytime == "관측불가" and sun_is_up:
            reasons = ["주야간"]
        elif final_cond == "최우수":
            reasons = []

        obs_reason = ", ".join(reasons) if reasons else "-"

        mw_suffix = ""
        if final_cond in ("최우수", "우수") and not sun_is_up:
            try:
                if mw_alt_deg >= 20:
                    mw_suffix = "(은하수)"
            except Exception:
                pass

        display_cond = f"{final_cond}{mw_suffix}" if mw_suffix else final_cond

        attrs = {
            "풍속":    f"{wsd} m/s" if wsd is not None else "-",
            "달_조명율": illum_str,
            "달_고도":  moon_alt_str,
            "은하수_고도": mw_alt_str,
            "날씨":    condition_kor or "-",
            "주야간":  day_night,
            "달_위상": moon_phase,
            "판단사유": obs_reason,
        }

        return display_cond, attrs

    # ── 날짜 지정 천문 계산 (HA 서비스용) ──────────────────────────────────
    async def calc_astronomical_for_date(
        self, lat: float, lon: float, target_date, eval_dt: "datetime | None" = None
    ) -> dict:
        if self._sf_eph is None or self._sf_ts is None:
            return {"error": "skyfield 라이브러리가 준비되지 않았습니다"}
        try:
            tz = self.api.tz
            sf_loc = _wgs84.latlon(lat, lon)
            result: dict = {}

            def _hm(t) -> str:
                return t.astimezone(tz).strftime("%H:%M")

            t0 = self._sf_ts.from_datetime(
                datetime(target_date.year, target_date.month, target_date.day, 0, 0, tzinfo=tz))
            t1 = self._sf_ts.from_datetime(
                datetime(target_date.year, target_date.month, target_date.day, 23, 59, tzinfo=tz))

            f_ss = _almanac.sunrise_sunset(self._sf_eph, sf_loc)
            sunrise = sunset = None
            for t, e in zip(*_almanac.find_discrete(t0, t1, f_ss)):
                local_t = t.astimezone(tz)
                if e and sunrise is None:
                    sunrise = _hm(local_t)
                elif not e and sunset is None:
                    sunset = _hm(local_t)
            result["sunrise"] = sunrise
            result["sunset"] = sunset

            _TW_MAP = {(2, 3): "dawn", (3, 2): "dusk", (0, 1): "astro_dawn", (1, 0): "astro_dusk"}
            f_tw = _almanac.dark_twilight_day(self._sf_eph, sf_loc)
            prev_e = int(f_tw(t0))
            for t, cur_e in zip(*_almanac.find_discrete(t0, t1, f_tw)):
                local_t = t.astimezone(tz)
                key = _TW_MAP.get((prev_e, int(cur_e)))
                if key and key not in result:
                    result[key] = _hm(local_t)
                prev_e = int(cur_e)

            t_noon = self._sf_ts.from_datetime(
                datetime(target_date.year, target_date.month, target_date.day, 12, 0, tzinfo=tz))
            phase_deg = _almanac.moon_phase(self._sf_eph, t_noon).degrees
            illum = round(_almanac.fraction_illuminated(self._sf_eph, "moon", t_noon) * 100)
            result["moon_phase"] = AstronomyMixin._moon_phase_name(phase_deg)
            result["moon_illumination"] = illum

            f_rs = _almanac.risings_and_settings(self._sf_eph, self._sf_eph["Moon"], sf_loc)
            moonrise = moonset = None
            for t, e in zip(*_almanac.find_discrete(t0, t1, f_rs)):
                local_t = t.astimezone(tz)
                if e and moonrise is None:
                    moonrise = _hm(local_t)
                elif not e and moonset is None:
                    moonset = _hm(local_t)
            result["moonrise"] = moonrise
            result["moonset"] = moonset

            weather_for_obs: dict = {
                "moon_illumination": illum,
                "moon_phase": result.get("moon_phase", ""),
            }
            weather_source = "천문만"
            weather_kor: str = "API 조회 불가"

            if "short" in self.api._approved_apis:
                try:
                    nx, ny = convert_grid(lat, lon)
                    now_kst = datetime.now(tz)
                    adj = now_kst - timedelta(minutes=10)
                    valid_hours = [h for h in [2, 5, 8, 11, 14, 17, 20, 23] if h <= adj.hour]
                    base_h = max(valid_hours) if valid_hours else 23
                    base_d = adj.strftime("%Y%m%d") if valid_hours else (adj - timedelta(days=1)).strftime("%Y%m%d")

                    short_data = await self.api._fetch(
                        "https://apis.data.go.kr/1360000/VilageFcstInfoService_2.0/getVilageFcst",
                        {"serviceKey": self.api.api_key, "dataType": "JSON",
                         "base_date": base_d, "base_time": f"{base_h:02d}00",
                         "nx": nx, "ny": ny, "numOfRows": 1500},
                    )
                    items = (short_data or {}).get("response", {}).get("body", {}).get("items", {}).get("item", [])
                    if items:
                        ref_dt = eval_dt or datetime(
                            target_date.year, target_date.month, target_date.day, 12, 0, tzinfo=tz)
                        ref_date_str = ref_dt.strftime("%Y%m%d")
                        ref_time_str = f"{ref_dt.hour:02d}00"

                        forecast_map: dict = {}
                        for it in items:
                            forecast_map.setdefault(
                                it["fcstDate"], {}
                            ).setdefault(it["fcstTime"], {})[it["category"]] = it["fcstValue"]

                        day_data = forecast_map.get(ref_date_str, {})
                        times = sorted(day_data.keys())
                        best_t = next((t for t in times if t >= ref_time_str), times[-1] if times else None)
                        if best_t:
                            slot = day_data[best_t]
                            sky = slot.get("SKY")
                            pty = slot.get("PTY")
                            kor = self.api._get_sky_kor(sky, pty)
                            cond_eng = self.api.kor_to_condition(kor)
                            if cond_eng:
                                weather_for_obs["current_condition"] = cond_eng
                                weather_for_obs["current_condition_kor"] = kor
                                weather_source = "날씨+천문"
                                weather_kor = kor
                            wsd_val = slot.get("WSD")
                            if wsd_val is None:
                                for t_key in sorted(day_data.keys()):
                                    v = day_data[t_key].get("WSD")
                                    if v is not None:
                                        wsd_val = v
                                        break
                            if wsd_val is not None:
                                weather_for_obs["WSD"] = wsd_val
                            _LOGGER.debug(
                                "천문 액션 단기예보 조회 성공: (%s, %s) → %s (%s)",
                                lat, lon, kor, ref_dt.strftime("%Y%m%d %H:%M")
                            )
                except Exception as e:
                    _LOGGER.warning("천문 액션 단기예보 조회 실패 (날씨 무시): %s", e)
            else:
                _LOGGER.debug("단기예보 API 미승인 → 달 조명율+달 고도+태양고도만으로 관측 조건 평가")

            obs_dt = eval_dt or datetime(
                target_date.year, target_date.month, target_date.day, 12, 0, tzinfo=tz)
            obs_cond, obs_attrs = self._eval_observation(weather_for_obs, obs_dt, lat, lon)
            try:
                from skyfield.api import Star as _Star
                _mw_center = _Star(ra_hours=(17 + 45/60 + 40.04/3600),
                                   dec_degrees=-(29 + 0/60 + 28.1/3600))
                t_eval = self._sf_ts.from_datetime(obs_dt)
                sf_loc_action = _wgs84.latlon(lat, lon)
                mw_astr = (self._sf_eph["Earth"] + sf_loc_action).at(t_eval).observe(_mw_center)
                mw_alt_action, _, _ = mw_astr.apparent().altaz()
                result["milkyway_altitude"] = round(mw_alt_action.degrees, 1)
            except Exception:
                result["milkyway_altitude"] = None

            result["observation_condition"] = obs_cond
            result["observation_attrs"]     = obs_attrs
            result["weather_source"]        = weather_source
            result["weather_condition"]     = weather_kor
            return result

        except Exception as e:
            _LOGGER.error("날짜별 천문 계산 실패: %s", e)
            return {"error": str(e)}
