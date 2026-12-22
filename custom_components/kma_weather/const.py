"""Constants for the KMA Weather integration."""
import hashlib
import math
from datetime import datetime, timedelta

from homeassistant.util import slugify

DOMAIN = "kma_weather"

CONF_API_KEY = "api_key"
CONF_LOCATION_ENTITY = "location_entity"
CONF_PREFIX = "prefix"
CONF_APPLY_DATE = "apply_date"
CONF_EXPIRE_DATE = "expire_date"

# 위치가 움직이는 기기(모바일)로 보는 location_entity 도메인. pause_zones 는 이 기기에만 적용·노출한다.
MOBILE_ENTITY_DOMAINS = ("device_tracker", "person")


def location_entity(entry) -> str:
    """통합 항목이 쓰는 위치 엔티티: 옵션에 값이 있으면 그것, 없으면 처음 설정한 값 (둘 다 없으면 "").

    옵션 화면은 처음 설정 값을 기본값으로 보여 주므로, 옵션에서 비우면 처음 설정한 위치로 돌아간다.
    위치를 "없음"(HA 기본 위치)으로 바꾸려면 항목을 다시 추가한다.
    """
    return entry.options.get(CONF_LOCATION_ENTITY) or entry.data.get(CONF_LOCATION_ENTITY) or ""


# 단기예보 발표 시각(KST): 02·05·08·11·14·17·20·23시. 발표 10분 뒤부터 조회한다.
# 23시 발표는 다음 날 00시 예보부터 담겨 있어, 그날 23시대에 쓰면 오늘 남은 시간(현재 날씨)의 예보가 없다.
# 그래서 23시 회차는 자정이 지난 뒤(다음 날 02시 회차 전까지)에 쓰고, 23시대에는 20시 회차를 쓴다.
_SAME_DAY_SHORT_BASE_HOURS = (2, 5, 8, 11, 14, 17, 20)
_LATE_SHORT_BASE_HOUR = 23
SHORT_BASE_DELAY = timedelta(minutes=10)


def short_base_time(now: datetime) -> tuple[str, str]:
    """지금 조회할 단기예보 발표 회차 (base_date "YYYYMMDD", base_time "HH00").

    단기예보 갱신·API 키 검사·천문 액션이 모두 이 규칙을 쓴다. 자정부터 02:09까지는 전날 23시 회차다.
    """
    adj = now - SHORT_BASE_DELAY
    if adj.date() < now.date():   # 00:00~00:09: 10분 전은 전날 23시대 → 전날 23시 회차
        return adj.strftime("%Y%m%d"), f"{_LATE_SHORT_BASE_HOUR:02d}00"
    past = [h for h in _SAME_DAY_SHORT_BASE_HOURS if h <= adj.hour]
    if past:
        return adj.strftime("%Y%m%d"), f"{past[-1]:02d}00"
    return (adj - timedelta(days=1)).strftime("%Y%m%d"), f"{_LATE_SHORT_BASE_HOUR:02d}00"


def entity_prefix(entry) -> str:
    """엔티티 ID 접두어: 센서·버튼·날씨가 모두 이 규칙(slugify)을 쓴다.

    새 항목은 설정 화면에서 slugify 결과와 같은 값(소문자·숫자·밑줄)만 받는다. 예전에 대문자·공백·한글로
    만든 항목도 올바른 엔티티 ID 가 되도록 여기서 한 번 더 바꾼다 (이미 올바른 값은 그대로다).
    """
    return slugify(entry.options.get(CONF_PREFIX) or entry.data.get(CONF_PREFIX) or "kma")


def is_valid_prefix(prefix: str) -> bool:
    """설정 화면에서 받는 접두어인지: slugify 해도 그대로인 값(소문자·숫자·밑줄, 밑줄로 시작·끝 없음)."""
    return bool(prefix) and slugify(prefix) == prefix


def entry_unique_id(api_key: str, prefix: str) -> str:
    """통합 항목 고유 ID: API 키의 SHA-256 해시와 접두사.

    고유 ID 는 로그·화면·다른 통합이 보는 곳에 나타날 수 있어 키 원문을 넣지 않는다. 키 자체는 API 호출에 필요해
    설정 항목의 data 에 그대로 저장되며, 이 함수가 그 저장을 대신하지는 않는다.
    """
    return f"{hashlib.sha256(api_key.encode()).hexdigest()}_{prefix}"


def is_mobile_entity(entity_id: str | None) -> bool:
    """location_entity 가 모바일 기기(device_tracker/person) 도메인인지 확인한다."""
    if not entity_id:
        return False
    return entity_id.split(".")[0] in MOBILE_ENTITY_DOMAINS


def convert_grid(lat: float, lon: float) -> tuple[int, int]:
    """WGS84 좌표를 기상청 격자 좌표로 변환 (원본 로직 완벽 복구)."""
    RE = 6371.00877  # 지구 반경(km)
    GRID = 5.0       # 격자 간격(km)
    SLAT1 = 30.0     # 투영 위도1(degree)
    SLAT2 = 60.0     # 투영 위도2(degree)
    OLON = 126.0     # 기준점 경도(degree)
    OLAT = 38.0      # 기준점 위도(degree)
    XO = 43          # 기준점 X좌표(GRID)
    YO = 136         # 기준점 Y좌표(GRID)

    DEGRAD = math.pi / 180.0
    re = RE / GRID
    slat1 = SLAT1 * DEGRAD
    slat2 = SLAT2 * DEGRAD
    olon = OLON * DEGRAD
    olat = OLAT * DEGRAD

    sn = math.tan(math.pi * 0.25 + slat2 * 0.5) / math.tan(math.pi * 0.25 + slat1 * 0.5)
    sn = math.log(math.cos(slat1) / math.cos(slat2)) / math.log(sn)
    sf = math.tan(math.pi * 0.25 + slat1 * 0.5)
    sf = math.pow(sf, sn) * math.cos(slat1) / sn
    ro = math.tan(math.pi * 0.25 + olat * 0.5)
    ro = re * sf / math.pow(ro, sn)

    ra = math.tan(math.pi * 0.25 + (lat) * DEGRAD * 0.5)
    ra = re * sf / math.pow(ra, sn)
    theta = lon * DEGRAD - olon
    if theta > math.pi: theta -= 2.0 * math.pi
    if theta < -math.pi: theta += 2.0 * math.pi
    theta *= sn

    x = math.floor(ra * math.sin(theta) + XO + 0.5)
    y = math.floor(ro - ra * math.cos(theta) + YO + 0.5)
    return int(x), int(y)


# ── 공통 지오 유틸리티 ────────────────────────────────────────────────────────

def safe_float(v: object) -> float | None:
    """
    값을 float으로 안전하게 변환한다.
    None, 빈 문자열, "-" 는 None을 반환한다.
    변환 실패 시 None을 반환한다.
    """
    try:
        if v is None or v == "" or v == "-":
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def haversine(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """두 위경도 좌표 간 거리를 킬로미터(km) 단위로 반환한다 (Haversine 공식)."""
    r = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = (math.sin(dlat / 2) ** 2
         + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2))
         * math.sin(dlon / 2) ** 2)
    return r * 2 * math.asin(math.sqrt(a))


# 한국 영역 경계 상수 (독도·이어도 포함)
# ── 서비스 액션 입력 주소 검증용 (엄격한 범위) ────────────────────────────
KOR_LAT_STRICT = (33.0, 38.7)
KOR_LON_STRICT = (124.0, 132.0)

# ── 기기 위치 좌표 유효성 검사용 (넓은 범위: 제주 남단·독도 포함) ──────────
KOR_LAT_LOOSE  = (32.0, 42.5)
KOR_LON_LOOSE  = (124.0, 132.5)


def is_korean_coord_strict(lat: float, lon: float) -> bool:
    """서비스 입력 주소 검증용 — 국내 행정구역 범위 내 좌표인지 검사한다."""
    return (KOR_LAT_STRICT[0] <= lat <= KOR_LAT_STRICT[1]
            and KOR_LON_STRICT[0] <= lon <= KOR_LON_STRICT[1])


def is_korean_coord_loose(lat: float, lon: float) -> bool:
    """기기 위치 유효성 검사용 — 한반도 인근 넓은 범위 내 좌표인지 검사한다."""
    if math.isnan(lat) or math.isnan(lon):
        return False
    return (KOR_LAT_LOOSE[0] <= lat <= KOR_LAT_LOOSE[1]
            and KOR_LON_LOOSE[0] <= lon <= KOR_LON_LOOSE[1])

# ── 기상특보 코드 → 한글 변환 ─────────────────────────────────────────────
# 대부분 (주의보, 경보) 2단계. 폭염만 2026년 개편으로 (주의보, 경보, 중대경보) 3단계.
WARN_TYPE_MAP: dict[str, tuple[str, ...]] = {
    "1":  ("강풍주의보",     "강풍경보"),
    "2":  ("호우주의보",     "호우경보"),
    "3":  ("한파주의보",     "한파경보"),
    "4":  ("건조주의보",     "건조경보"),
    "5":  ("폭풍해일주의보", "폭풍해일경보"),
    "6":  ("풍랑주의보",     "풍랑경보"),
    "7":  ("태풍주의보",     "태풍경보"),
    "8":  ("대설주의보",     "대설경보"),
    "9":  ("황사주의보",     "황사경보"),
    "10": ("안개주의보",     "안개경보"),
    "11": ("지진해일주의보", "지진해일경보"),
    "12": ("폭염주의보",     "폭염경보",   "폭염중대경보"),
    "13": ("열대야주의보",   "열대야경보"),
}

# ── API 서비스 정보 ──────────────────────────────────────────────────────
API_SERVICES: dict[str, tuple[str, str]] = {
    "short":   ("기상청 단기예보",        "https://www.data.go.kr/data/15084084/openapi.do"),
    "mid":     ("기상청 중기예보",        "https://www.data.go.kr/data/15059468/openapi.do"),
    "air":     ("에어코리아 대기오염정보", "https://www.data.go.kr/data/15073861/openapi.do"),
    "station": ("에어코리아 측정소정보",  "https://www.data.go.kr/data/15073877/openapi.do"),
    "warning": ("기상특보 조회서비스",    "https://www.data.go.kr/data/15000415/openapi.do"),
    "pollen":  ("기상청 생활기상지수",    "https://www.data.go.kr/data/15085289/openapi.do"),
    "uv":      ("기상청 생활기상지수(자외선)", "https://www.data.go.kr/data/15085288/openapi.do"),
}

# ── 미신청으로 판단하는 resultCode 목록 ─────────────────────────────────
# 22(일일 요청 한도 초과)와 32(트래픽 초과, config_flow 안내 문구 기준)는 일시적 실패라 넣지 않는다.
# 넣으면 예보 캐시·중기예보 저장본·오늘 기온 요약을 지우고 "활용신청되지 않았다"는 알림을 보내게 된다.
UNSUBSCRIBED_CODES: frozenset[str] = frozenset({"20", "21", "30", "31", "33"})

# ── 꽃가루 등급 ──────────────────────────────────────────────────────────
POLLEN_GRADE: dict[str, str] = {"0": "좋음", "1": "보통", "2": "나쁨", "3": "매우나쁨"}

# ── 꽃가루 제공 시즌 (시작월, 종료월 포함) ─────────────────────────────
POLLEN_SEASONS: dict[str, tuple[int, int]] = {
    "oak": (4, 6), "pine": (4, 6), "grass": (8, 10)
}

# ── 자외선지수 등급 기준 (기상청 생활기상지수 API 문서 공식 기준) ────────
# 낮음 0~2, 보통 3~5, 높음 6~7, 매우높음 8~10, 위험 11이상
UV_GRADES: tuple[tuple[int, str], ...] = (
    (3, "낮음"), (6, "보통"), (8, "높음"), (11, "매우높음"),
)
UV_GRADE_MAX = "위험"
