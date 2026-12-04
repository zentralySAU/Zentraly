"""Shared Home Assistant lifecycle for Zentraly entities."""

from collections.abc import Awaitable, Callable, Mapping
from typing import Any, cast, override

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import ZentralyUpdateCoordinator
from .models import ZentralyDevice


def get_platform_api[ApiT](
    device: ZentralyDevice, api_type: type[ApiT], *, endpoint: int | None = None
) -> ApiT:
    """Reuse the API whose readers were prepared before entity setup."""
    if device.coordinator is not None:
        return device.coordinator.get_api(api_type, endpoint=endpoint or 1)
    if endpoint is None:
        return cast(ApiT, cast(Any, api_type)(device))
    return cast(ApiT, cast(Any, api_type)(device, endpoint=endpoint))


async def read_api_value(api: Any, method: str) -> Any:
    """Resolve the public API method when the read executes."""
    return await getattr(api, method)()


class ZentralyEntity(CoordinatorEntity[ZentralyUpdateCoordinator]):
    """Keep the same subscriptions and scheduling across platforms."""

    _attr_has_entity_name = True

    def __init__(
        self,
        device: ZentralyDevice,
        readers: Mapping[Any, Callable[[], Awaitable[Any]]],
        *,
        endpoint: int = 1,
        api: Any = None,
        enabled: Callable[[], bool] | None = None,
    ) -> None:
        """Bind state to one physical device and endpoint."""
        self._device = device
        self._endpoint = endpoint
        self._readers = readers
        self._api = api
        self._read_enabled = enabled or (lambda: True)
        self._standalone = device.coordinator is None
        # A detached entity is bound when added to its platform.
        if device.coordinator is not None:
            super().__init__(device.coordinator)

    @property
    @override
    def available(self) -> bool:
        """Combine coordinator state with transport and per-device reachability."""
        return (
            self._device.available
            and self._device.connected
            and (self._standalone or super().available)
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Subscribe through CoordinatorEntity after all initial readers are ready."""
        if self._standalone:
            if self._device.coordinator is None:
                self._device.coordinator = ZentralyUpdateCoordinator(
                    self.hass,
                    None,
                    self._device,
                    periodic_polling=self._device.supports_periodic_polling,
                )
            super().__init__(self._device.coordinator)
            if self._api is not None:
                self.coordinator.add_api(
                    type(self._api), self._api, endpoint=self._endpoint
                )
            for capability, reader in self._readers.items():
                self.coordinator.add_reader(
                    capability,
                    reader,
                    endpoint=self._endpoint,
                    enabled=self._read_enabled,
                )
            self.coordinator.async_subscribe()
        await super().async_added_to_hass()
        self._handle_coordinator_update()
        if self._standalone and self._readers:
            self.async_schedule_update_ha_state(force_refresh=True)

        @callback
        def release() -> None:
            if self._standalone and not list(self.coordinator.async_contexts()):
                self.coordinator.async_unsubscribe()
                self.hass.async_create_task(self.coordinator.async_shutdown())

        self.async_on_remove(release)

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Apply only this endpoint's cached capabilities before publishing."""
        updates = {
            capability: value
            for (endpoint, capability), value in self.coordinator.data.items()
            if endpoint == self._endpoint
        }
        self._handle_state_update(updates)
        handler = getattr(self, "_handle_device_state", None)
        if handler is not None:
            handler()
        super()._handle_coordinator_update()

    def _handle_state_update(self, updates: dict[Any, Any]) -> None:
        """Apply cached data in a platform-specific entity."""

    @override
    async def async_update(self) -> None:
        """Share explicit refreshes without cancelling another caller's read."""
        if not self._device.connected and self._standalone:
            return
        if not hasattr(self, "coordinator"):
            for capability, reader in self._readers.items():
                await self._device.async_refresh_dependencies(
                    capability, endpoint=self._endpoint
                )
                value = await reader() if self._read_enabled() else None
                self._handle_state_update({capability: value})
            return
        await self.coordinator.async_refresh()
        self._handle_coordinator_update()

    def _update_confirmed(self, updates: dict[Any, Any]) -> None:
        """Keep successful actions in the same cache as reads and reports."""
        if hasattr(self, "coordinator"):
            self.coordinator.async_update_partial(updates, endpoint=self._endpoint)

    async def _async_wait_for_refresh(self) -> None:
        """Order entity actions after a refresh already in flight."""
        if hasattr(self, "coordinator"):
            await self.coordinator.async_wait_for_refresh()

    @property
    @override
    def device_info(self) -> DeviceInfo:
        """Expose registry metadata while preserving parent/subentry relationships."""
        return self._device.device_info
