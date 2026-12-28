import logging
from homeassistant.components.weather import (
    WeatherEntity,
    WeatherEntityFeature,
    Forecast
)
from homeassistant.const import (
    UnitOfTemperature,
    UnitOfSpeed,
)
from homeassistant.core import callback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.helpers.entity import DeviceInfo
from .const import DOMAIN, entity_prefix, safe_float

_LOGGER = logging.getLogger(__name__)

async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([KMAWeather(coordinator, entry)])

class KMAWeather(CoordinatorEntity, WeatherEntity):

    _attr_has_entity_name = False
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_native_wind_speed_unit = UnitOfSpeed.METERS_PER_SECOND
    _attr_supported_features = (
        WeatherEntityFeature.FORECAST_DAILY |
        WeatherEntityFeature.FORECAST_TWICE_DAILY |
        WeatherEntityFeature.FORECAST_HOURLY
    )

    def __init__(self, coordinator, entry):
        super().__init__(coordinator)
        self._sent_forecasts = None
        prefix = entity_prefix(entry)

        self.entity_id = f"weather.{prefix}_weather"
        self._attr_name = "날씨 요약"
        self._attr_unique_id = f"{entry.entry_id}_weather_summary"

        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="Murianwind",
            model="integration"
        )

    @callback
    def _handle_coordinator_update(self) -> None:
        """갱신되면 상태를 기록하고, 예보가 바뀌었으면 구독 중인 화면에도 새 예보를 보낸다.

        알림은 API 호출 횟수만 늘어도 오므로, 마지막으로 보낸 예보와 같으면 보내지 않는다.
        """
        super()._handle_coordinator_update()
        weather = (self.coordinator.data or {}).get("weather", {})
        forecasts = tuple(weather.get(key) for key in ("forecast_daily", "forecast_twice_daily", "forecast_hourly"))
        if forecasts != self._sent_forecasts:
            self._sent_forecasts = forecasts
            self.hass.async_create_task(self.async_update_listeners(None))

    def _get_safe_val(self, key):
        """weather dict에서 키 값을 꺼낸다. safe_float/int 변환은 호출부에서 처리."""
        return (self.coordinator.data or {}).get("weather", {}).get(key)

    @property
    def native_temperature(self):
        return safe_float(self._get_safe_val("TMP"))

    @property
    def humidity(self):
        v = safe_float(self._get_safe_val("REH"))
        return int(v) if v is not None else None

    @property
    def native_wind_speed(self):
        return safe_float(self._get_safe_val("WSD"))

    @property
    def wind_bearing(self):
        return safe_float(self._get_safe_val("VEC"))

    @property
    def condition(self):
        """현재 날씨 상태(HA 표준 영문)를 반환합니다.

        current_condition 은 coordinator 에서 current_condition_kor 와
        항상 동기화되어 저장되므로, 두 값은 동일한 기상 상태를 나타냅니다.
        """
        # ── [수정] 'current_condition_eng'(없는 키) → 'current_condition' ──
        return self._get_safe_val("current_condition")

    @property
    def extra_state_attributes(self):
        w = (self.coordinator.data or {}).get("weather", {})
        return {
            "today_max": w.get("TMX_today"),
            "today_min": w.get("TMN_today"),
            "tomorrow_max": w.get("TMX_tomorrow"),
            "tomorrow_min": w.get("TMN_tomorrow"),
            "rain_start": w.get("rain_start_time"),
            "apparent_temp": w.get("apparent_temp"),
            "address": w.get("address"),
        }

    async def async_forecast_daily(self) -> list[Forecast]:
        return (self.coordinator.data or {}).get("weather", {}).get("forecast_daily", [])

    async def async_forecast_twice_daily(self) -> list[Forecast]:
        return (self.coordinator.data or {}).get("weather", {}).get("forecast_twice_daily", [])

    async def async_forecast_hourly(self) -> list[Forecast]:
        return (self.coordinator.data or {}).get("weather", {}).get("forecast_hourly", [])
