"""API 호출 횟수 집계 — 하루 단위 카운터를 기기 간에 공유하고 저장소에 보존한다.

KMAWeatherUpdateCoordinator 에 섞어 쓰는 믹스인이다. 호스트는 `self.hass`, `self.api`,
`self.async_update_listeners()` 를 사용한다. `_init_api_counter()` 는 `self.api` 를 만든 뒤에
호출해야 한다 (끝에서 `_inject_counter()` 가 `self.api` 에 카운터를 건다).
"""
import logging
from datetime import datetime, timedelta, timezone

from homeassistant.helpers.storage import Store

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


class ApiCallCounterMixin:
    def _init_api_counter(self, hass) -> None:
        self._api_call_counts: dict[str, int] = {
            "단기예보": 0, "중기예보": 0,
            "에어코리아_측정소": 0, "에어코리아_대기": 0,
            "기상특보": 0, "꽃가루": 0, "자외선지수": 0,
        }
        self._api_call_date: str | None = None
        self._api_call_store = Store(hass, version=1, key=f"{DOMAIN}_global_api_calls")
        self._api_call_store_loaded = False
        self._inject_counter()

    @property
    def _shared_counts(self) -> dict[str, int]:
        return self.hass.data.setdefault(f"{DOMAIN}_api_call_counts", {
            "단기예보": 0, "중기예보": 0,
            "에어코리아_측정소": 0, "에어코리아_대기": 0,
            "기상특보": 0, "꽃가루": 0, "자외선지수": 0,
            "date": None,
        })

    def _inject_counter(self, reason: str = "자동 업데이트") -> None:
        def _increment(key: str) -> None:
            now_date = datetime.now(self.api.tz).strftime("%Y%m%d")
            shared = self._shared_counts
            if shared.get("date") and shared["date"] != now_date:
                for k in list(shared.keys()):
                    if k not in ("date", "last_reason"):
                        shared[k] = 0
                _LOGGER.debug("API 호출 카운터 자정 초기화: %s → %s", shared["date"], now_date)
                self.hass.async_create_task(self._save_api_calls())
            shared["date"] = now_date
            shared["last_reason"] = reason
            if key in shared:
                shared[key] += 1
            self._api_call_date = now_date
            if key in self._api_call_counts:
                self._api_call_counts[key] = shared[key]
            self.hass.async_create_task(self._notify_api_counter_listeners())
        self.api._call_counter_ref = _increment

    async def _restore_api_calls(self) -> None:
        if self._api_call_store_loaded:
            return
        try:
            stored = await self._api_call_store.async_load()
            if stored:
                tz = getattr(self.api, "tz", timezone(timedelta(hours=9)))
                today = datetime.now(tz).strftime("%Y%m%d")
                if stored.get("date") == today:
                    shared = self._shared_counts
                    if shared.get("date") != today:
                        for key in self._api_call_counts:
                            val = int(stored.get(key, 0))
                            self._api_call_counts[key] = val
                            shared[key] = val
                        shared["date"] = today
                        self._api_call_date = today
                        _LOGGER.debug("API 호출 카운터 복구 성공: %s", self._api_call_counts)
        except Exception as e:
            _LOGGER.debug("API 호출 카운터 복구 실패 (무시): %s", e)
        self._api_call_store_loaded = True

    async def _save_api_calls(self) -> None:
        try:
            await self._api_call_store.async_save({
                "date": self._api_call_date or datetime.now(self.api.tz).strftime("%Y%m%d"),
                **self._api_call_counts,
            })
        except Exception as e:
            _LOGGER.debug("API 호출 카운터 저장 실패: %s", e)

    def api_call_total(self) -> int:
        shared = self._shared_counts
        return sum(v for k, v in shared.items() if k not in ("date", "last_reason"))

    async def _notify_api_counter_listeners(self) -> None:
        try:
            self.async_update_listeners()
            for entry_id, coordinator in self.hass.data.get(DOMAIN, {}).items():
                if coordinator is not self and hasattr(coordinator, "async_update_listeners"):
                    coordinator.async_update_listeners()
        except Exception as e:
            _LOGGER.debug("API 호출 카운터 알림 실패 (무시): %s", e)
