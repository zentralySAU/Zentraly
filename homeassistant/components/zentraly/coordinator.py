"""Coordinate reads and partial reports for one Zentraly device."""

import asyncio
from collections.abc import Awaitable, Callable
from enum import Enum
import logging
from typing import Any, cast, override

from zentraly import ZentralyApiError

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import DOMAIN, SCAN_INTERVAL
from .models import ZentralyConfigEntry, ZentralyDevice

_LOGGER = logging.getLogger(__name__)
_READ_FAILED = object()
CONNECTION_TIMEOUT = 30


class ZentralyUpdateCoordinator(DataUpdateCoordinator[dict[tuple[int, Enum], Any]]):
    """Share device state without coupling individual entity platforms."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ZentralyConfigEntry | None,
        device: ZentralyDevice,
        *,
        periodic_polling: bool = True,
    ) -> None:
        """Initialize a device-scoped coordinator using the existing connection."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=device.device_id,
            update_interval=SCAN_INTERVAL if periodic_polling else None,
        )
        self._entry = entry
        self.device = device
        self.data = {}
        self.readers: dict[tuple[int, Enum], Callable[[], Awaitable[Any]]] = {}
        self.apis: dict[tuple[type, int], Any] = {}
        self._subscriptions: list[Callable[[], None]] = []
        self._suspended: set[tuple[int, Enum]] = set()
        self._versions: dict[tuple[int, Enum], int] = {}
        self._refresh_task: asyncio.Task[None] | None = None
        self._connected = asyncio.Event()
        self._initial_refresh_complete = False
        self._subscribed = False
        self._enabled: dict[tuple[int, Enum], Callable[[], bool]] = {}
        self._enabled_state: dict[tuple[int, Enum], bool] = {}
        if entry is not None:
            entry.async_on_unload(self.async_unsubscribe)

    @callback
    def async_subscribe(self) -> None:
        """Own subscriptions once for all entities of this physical device."""
        if self._subscribed:
            return
        self._subscribed = True
        self._subscriptions.extend(
            (
                self.device.add_state_listener(self._async_device_changed),
                self.device.add_connection_state_listener(
                    self._async_connection_changed
                ),
            )
        )

    @callback
    def async_unsubscribe(self) -> None:
        """Release report and connection listeners symmetrically."""
        for unsubscribe in self._subscriptions:
            unsubscribe()
        self._subscriptions.clear()
        self._subscribed = False

    @override
    async def _async_setup(self) -> None:
        """Wait for the shared transport before the first state read."""
        self.async_subscribe()
        if self.device.connected:
            self._connected.set()
        try:
            async with asyncio.timeout(CONNECTION_TIMEOUT):
                await self._connected.wait()
        except TimeoutError as err:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="setup_cannot_connect",
                translation_placeholders={"device_id": self.device.device_id},
            ) from err

    @callback
    def _async_connection_changed(self, connected: bool) -> None:
        """Publish availability and refresh state after reconnection."""
        if connected:
            self._connected.set()
            if self._initial_refresh_complete:
                self._create_task(
                    self.async_refresh(),
                    f"Reconnect Zentraly state: {self.device.device_id}",
                )
        else:
            self._connected.clear()
        self.async_update_listeners()

    def add_api[ApiT](
        self, api_type: type[ApiT], api: ApiT, *, endpoint: int = 1
    ) -> ApiT:
        """Keep one public API and report subscription per platform and endpoint."""
        key = (api_type, endpoint)
        if key not in self.apis:
            self.apis[key] = api
            subscribe = getattr(api, "add_state_listener", None)
            if subscribe is not None:
                self._subscriptions.append(
                    subscribe(
                        lambda updates: self.async_update_partial(
                            updates, endpoint=endpoint
                        )
                    )
                )
        return cast(ApiT, self.apis[key])

    def get_api[ApiT](self, api_type: type[ApiT], *, endpoint: int = 1) -> ApiT:
        """Return the platform API prepared before the initial read."""
        return cast(ApiT, self.apis[(api_type, endpoint)])

    @callback
    def _async_device_changed(self) -> None:
        """Publish library dependency and availability changes."""
        for key, enabled in self._enabled.items():
            current = enabled()
            if (not current and self._enabled_state[key]) or not self.device.available:
                self._versions[key] = self._versions.get(key, 0) + 1
            if not current:
                self.data[key] = None
            self._enabled_state[key] = current
        self.async_update_listeners()

    @callback
    def async_update_partial[KeyT: Enum](
        self, updates: dict[KeyT, Any], *, endpoint: int = 1
    ) -> None:
        """Merge a report without postponing fallback reads of other fields."""
        for capability, value in updates.items():
            key = (endpoint, capability)
            self.data[key] = value
            self._versions[key] = self._versions.get(key, 0) + 1
        self.last_update_success = True
        self.last_exception = None
        self.async_update_listeners()

    @callback
    def suspend_read(self, endpoint: int, capability: Enum, suspended: bool) -> None:
        """Keep an optimistic timer value while its debounced write is pending."""
        key = (endpoint, capability)
        if suspended:
            self._suspended.add(key)
            self._versions[key] = self._versions.get(key, 0) + 1
        else:
            self._suspended.discard(key)

    def _create_task(self, target: Any, name: str) -> asyncio.Task[None]:
        """Tie refreshes to their config entry or Home Assistant lifecycle."""
        if self._entry is not None:
            return self._entry.async_create_background_task(self.hass, target, name)
        return self.hass.async_create_background_task(target, name)

    def add_reader(
        self,
        capability: Enum,
        reader: Callable[[], Awaitable[Any]],
        *,
        endpoint: int = 1,
        enabled: Callable[[], bool] | None = None,
    ) -> None:
        """Register a public API read and its library-owned prerequisites."""
        key = (endpoint, capability)
        check = enabled or (lambda: True)
        self._enabled[key] = check
        self._enabled_state[key] = check()

        async def read() -> Any:
            await self.device.async_refresh_dependencies(capability, endpoint=endpoint)
            if not check():
                return None
            return await reader()

        self.readers[key] = read

    @override
    async def async_refresh(self) -> None:
        """Share the complete refresh before HA acquires its refresh lock."""
        if self._refresh_task is None or self._refresh_task.done():
            self._refresh_task = self._create_task(
                super().async_refresh(),
                f"Refresh Zentraly state: {self.device.device_id}",
            )
            self._refresh_task.add_done_callback(self._async_refresh_done)
        await asyncio.shield(self._refresh_task)

    @callback
    def _async_refresh_done(self, task: asyncio.Task[None]) -> None:
        """Release the refresh after HA has published its result."""
        if self._refresh_task is task:
            self._refresh_task = None

    async def async_wait_for_refresh(self) -> None:
        """Let an in-flight reconnect read finish before an entity action."""
        if self._refresh_task is not None:
            await asyncio.shield(self._refresh_task)

    @override
    async def _async_update_data(self) -> dict[tuple[int, Enum], Any]:
        """Read the state without treating a missing connection as a data loss."""
        if not self.device.connected:
            if not self._initial_refresh_complete:
                raise ConfigEntryNotReady(
                    translation_domain=DOMAIN,
                    translation_key="setup_cannot_connect",
                    translation_placeholders={"device_id": self.device.device_id},
                )
            return self.data
        data = await self._async_read()
        self._initial_refresh_complete = True
        return data

    async def _async_read(self) -> dict[tuple[int, Enum], Any]:
        """Preserve newer reports and successful readings after a partial failure."""
        versions = self._versions.copy()
        tasks = {
            key: self.hass.async_create_task(
                self._async_read_value(reader), f"Read Zentraly {key}"
            )
            for key, reader in self.readers.items()
            if key not in self._suspended
        }
        try:
            await asyncio.gather(*tasks.values())
        finally:
            for task in tasks.values():
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks.values(), return_exceptions=True)
        for key, task in tasks.items():
            if (
                not task.cancelled()
                and task.exception() is None
                and task.result() is not _READ_FAILED
                and self._versions.get(key, 0) == versions.get(key, 0)
            ):
                self.data[key] = task.result()
        return self.data

    async def _async_read_value(self, reader: Callable[[], Awaitable[Any]]) -> Any:
        """Isolate recoverable errors in an HA-owned coroutine task."""
        try:
            return await reader()
        except ZentralyApiError as err:
            _LOGGER.debug("Unable to refresh %s: %s", self.device.device_id, err)
            return _READ_FAILED
