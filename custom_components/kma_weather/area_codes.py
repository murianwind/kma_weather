"""구역코드 매핑 — 중기예보(육상·기온) 구역, 기상특보 구역, 행정구역(꽃가루·자외선지수).

좌표 → 코드 변환 함수와, 호스트(KMAWeatherUpdateCoordinator)에 섞어 쓰는 믹스인을 둔다.

믹스인이 호스트에 기대는 것:
- `self.hass`, `self.api`(`.tz`, `._pollen_cache`)
- `self._wf_am_today`, `self._wf_pm_today` — 구역이 바뀌면 `_resolve_area_codes()` 가 오전/오후 요약을 비운다
"""
import json
import logging
import pathlib
from datetime import datetime

from .const import convert_grid, haversine

_LOGGER = logging.getLogger(__name__)


# ── 중기예보 구역코드 테이블 (area.json) ────────────────────────────────────
_AREA: dict = {}
TEMP_ID_COORDS: dict[str, tuple[float, float]] = {}
EXCLUDE_FROM_NEAREST: frozenset[str] = frozenset()
LAND_CODE_MAP: list[tuple[str, str]] = []
LAND_CODE_MAP_SORTED: list[tuple[str, str]] = []
WARN_AREA: list[list] = []


def load_area_data() -> None:
    """area.json과 warn_area.json을 동기 로드한다. executor_job에서 실행."""
    global _AREA, TEMP_ID_COORDS, EXCLUDE_FROM_NEAREST, LAND_CODE_MAP, LAND_CODE_MAP_SORTED, WARN_AREA
    _AREA = json.loads((pathlib.Path(__file__).parent / "area.json").read_text(encoding="utf-8"))
    TEMP_ID_COORDS = {k: tuple(v) for k, v in _AREA["temp"].items()}
    EXCLUDE_FROM_NEAREST = frozenset(_AREA["exclude"])
    LAND_CODE_MAP = [tuple(x) for x in _AREA["land"]]
    LAND_CODE_MAP_SORTED = sorted(LAND_CODE_MAP, key=lambda x: len(x[0]), reverse=True)
    WARN_AREA = json.loads((pathlib.Path(__file__).parent / "warn_area.json").read_text(encoding="utf-8"))


def land_code(temp_id: str) -> str | None:
    for prefix, land in LAND_CODE_MAP_SORTED:
        if temp_id.startswith(prefix):
            return land
    _LOGGER.warning("land_code: '%s'에 매칭되는 중기예보 구역코드 없음 (area.json 손상 가능성)", temp_id)
    return None


def calc_reg_ids(lat: float, lon: float) -> tuple[str | None, str | None]:
    """좌표 → (reg_id_temp, reg_id_land)"""
    best_id, best_dist = None, float("inf")
    for tid, (tlat, tlon) in TEMP_ID_COORDS.items():
        if tid in EXCLUDE_FROM_NEAREST:
            continue
        d = haversine(lat, lon, tlat, tlon)
        if d < best_dist:
            best_dist, best_id = d, tid
    return (best_id, land_code(best_id)) if best_id else (None, None)


def calc_warn_area_code(lat: float, lon: float) -> str | None:
    """좌표 → 특보구역코드"""
    best_code, best_dist = None, float("inf")
    for row in WARN_AREA:
        d = haversine(lat, lon, row[0], row[1])
        if d < best_dist:
            best_dist, best_code = d, row[2]
    return best_code


async def ensure_area_data_loaded(hass) -> None:
    """구역코드 테이블이 비어 있으면 executor 에서 읽어 온다."""
    if not TEMP_ID_COORDS:
        await hass.async_add_executor_job(load_area_data)


class AreaCodeMixin:
    def _init_area_codes(self) -> None:
        self._cached_area_lat: float | None = None
        self._cached_area_lon: float | None = None
        self._cached_nx: int | None = None
        self._cached_ny: int | None = None
        self._cached_reg_id_temp: str | None = None
        self._cached_reg_id_land: str | None = None
        self._cached_warn_area_code: str | None = None

        # 꽃가루·자외선지수는 기상청이 배포하는 동일한 행정구역코드 파일
        # (admin_area_map.json)을 쓴다. 완전히 같은 데이터라 캐시도
        # find_pollen_area/find_uv_area가 함께 공유한다 — 매 갱신마다
        # 같은 좌표로 지역을 두 번 계산하지 않는다.
        self._admin_area_data: list[dict] | None = None
        self._admin_cached_area_no: str | None = None
        self._admin_cached_area_name: str = ""
        self._admin_cached_lat: float | None = None
        self._admin_cached_lon: float | None = None

    def _resolve_area_codes(self, lat: float, lon: float) -> tuple:
        is_moved = False
        if (self._cached_area_lat is not None
                and haversine(self._cached_area_lat, self._cached_area_lon, lat, lon) > 2.0):
            is_moved = True

        if not is_moved and self._cached_area_lat is not None:
            return (
                self._cached_nx, self._cached_ny,
                self._cached_reg_id_temp, self._cached_reg_id_land,
                self._cached_warn_area_code,
            )

        nx, ny = convert_grid(lat, lon)
        reg_id_temp, reg_id_land = calc_reg_ids(lat, lon)
        warn_area_code = calc_warn_area_code(lat, lon)

        self._cached_area_lat = lat
        self._cached_area_lon = lon
        self._admin_cached_lat = None
        self._admin_cached_lon = None
        for kind in ("pine", "oak", "grass"):
            self.api._pollen_cache[kind] = {
                "today": None, "tomorrow": None,
                "today_date": None, "tomorrow_date": None,
            }
        # 옮겨 간 곳의 요약이 아니므로 비운다. 이전 좌표가 없는 첫 계산(재시작 직후)은 이동이 아니라
        # 저장소에서 복구한 요약을 그대로 둔다.
        if is_moved:
            if datetime.now(self.api.tz).hour < 11:
                self._wf_am_today = None
            self._wf_pm_today = None
        self._cached_nx = nx
        self._cached_ny = ny
        self._cached_reg_id_temp = reg_id_temp
        self._cached_reg_id_land = reg_id_land
        self._cached_warn_area_code = warn_area_code

        _LOGGER.debug(
            "구역코드 갱신: nx=%s ny=%s reg_temp=%s reg_land=%s warn=%s",
            nx, ny, reg_id_temp, reg_id_land, warn_area_code,
        )
        return nx, ny, reg_id_temp, reg_id_land, warn_area_code

    def _load_admin_area_map(self) -> None:
        try:
            json_path = pathlib.Path(__file__).parent / "admin_area_map.json"
            with open(json_path, encoding="utf-8") as f:
                self._admin_area_data = json.load(f)
            _LOGGER.debug("행정구역코드 룩업 로드 완료: %d개 읍면동", len(self._admin_area_data))
        except Exception as e:
            _LOGGER.warning("행정구역코드 룩업 로드 실패 (admin_area_map.json 누락?): %s", e)
            self._admin_area_data = None

    async def _find_admin_area(self, lat: float, lon: float) -> tuple[str, str]:
        """
        꽃가루·자외선지수 공용 지역코드(10자리 행정동코드) 룩업.

        두 API는 기상청이 배포하는 동일한 지역코드표(2026-07-01자, admin_area_map.json)를
        쓴다 — 실제로 대조해서 완전히 같은 데이터임을 확인했다. 그래서 파일도
        하나, 좌표→지역 매칭 로직과 캐시도 하나만 두고 find_pollen_area/
        find_uv_area가 이 함수를 그대로 공유한다.
        """
        if (self._admin_cached_lat == lat
                and self._admin_cached_lon == lon
                and self._admin_cached_area_no):
            return self._admin_cached_area_no, self._admin_cached_area_name

        if not self._admin_area_data:
            try:
                await self.hass.async_add_executor_job(self._load_admin_area_map)
            except Exception as e:
                _LOGGER.warning("admin_area_map.json 로드 실패: %s", e)
            if not self._admin_area_data:
                _LOGGER.warning("admin_area_map.json 로드 실패 → 꽃가루/자외선지수 조회 불가")
                return "", ""

        best, best_d = None, float("inf")
        for r in self._admin_area_data:
            d = (r["la"] - lat) ** 2 + (r["lo"] - lon) ** 2
            if d < best_d:
                best_d, best = d, r

        if best:
            self._admin_cached_lat = lat
            self._admin_cached_lon = lon
            self._admin_cached_area_no = best["c"]
            self._admin_cached_area_name = best["n"]
            _LOGGER.debug("행정구역 지역 매칭: (%.4f, %.4f) → %s (%s)", lat, lon, best["n"], best["c"])
            return best["c"], best["n"]

        _LOGGER.warning("행정구역 지역 매칭 실패: (%.4f, %.4f)", lat, lon)
        return "", ""

    async def find_pollen_area(self, lat: float, lon: float) -> tuple[str, str]:
        return await self._find_admin_area(lat, lon)

    async def find_uv_area(self, lat: float, lon: float) -> tuple[str, str]:
        return await self._find_admin_area(lat, lon)
