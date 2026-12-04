"""Switch platform for Zentraly."""

from functools import partial
from typing import Any, override

from zentraly import SwitchCapability, ZentralySwitchApi

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .actions import translate_action_errors
from .const import DOMAIN
from .coordinator import ZentralyUpdateCoordinator
from .entity import ZentralyEntity, get_platform_api, read_api_value
from .models import ZentralyConfigEntry, ZentralyDevice

PARALLEL_UPDATES = 1

_OPENTHERM_CAPABILITIES = frozenset(
    {
        SwitchCapability.COMFORT_MODE,
    }
)

_CONFIG_CAPABILITIES = frozenset(
    {
        SwitchCapability.CHILD_LOCK,
        SwitchCapability.ALWAYS_ON_DISPLAY,
        SwitchCapability.ALWAYS_ON_LED,
        SwitchCapability.DISCONNECT_ON_ERROR,
        SwitchCapability.COMFORT_MODE,
        SwitchCapability.FORCED_MODE,
        SwitchCapability.RETURN_TO_CRONO,
        SwitchCapability.TIMER_OFF_ENABLE,
        SwitchCapability.HIGH_VOLTAGE_PROTECTION,
        SwitchCapability.LOW_VOLTAGE_PROTECTION,
        SwitchCapability.HIGH_POWER_PROTECTION,
    }
)


_READ_METHODS = {
    SwitchCapability.POWER: "async_get_power",
    SwitchCapability.CHILD_LOCK: "async_get_child_lock",
    SwitchCapability.ALWAYS_ON_DISPLAY: "async_get_always_on_display",
    SwitchCapability.ALWAYS_ON_LED: "async_get_always_on_led",
    SwitchCapability.DISCONNECT_ON_ERROR: "async_get_disconnect_on_error",
    SwitchCapability.COMFORT_MODE: "async_get_comfort_mode",
    SwitchCapability.FORCED_MODE: "async_get_forced_mode",
    SwitchCapability.TIMER_OFF_ENABLE: "async_get_timer_off_enable",
    SwitchCapability.RETURN_TO_CRONO: "async_get_return_to_crono",
    SwitchCapability.HIGH_VOLTAGE_PROTECTION: "async_get_high_voltage_protection",
    SwitchCapability.LOW_VOLTAGE_PROTECTION: "async_get_low_voltage_protection",
    SwitchCapability.HIGH_POWER_PROTECTION: "async_get_high_power_protection",
}


def _read_enabled(device: ZentralyDevice, capability: SwitchCapability) -> bool:
    """Keep OpenTherm fields inactive while their transport is unavailable."""
    return capability not in _OPENTHERM_CAPABILITIES or device.opentherm_connected


def prepare_coordinator(
    device: ZentralyDevice, coordinator: ZentralyUpdateCoordinator
) -> None:
    """Prepare public APIs and readers before the corresponding entities load."""
    for endpoint in device.channel_endpoints:
        api = coordinator.add_api(
            ZentralySwitchApi,
            ZentralySwitchApi(device, endpoint=endpoint),
            endpoint=endpoint,
        )
        for capability, method in _READ_METHODS.items():
            if api.supports(capability):
                coordinator.add_reader(
                    capability,
                    getattr(api, method),
                    endpoint=endpoint,
                    enabled=partial(_read_enabled, device, capability),
                )


def _create_switch_entities(
    device: ZentralyDevice,
) -> list[ZentralySwitch]:
    """Create switch entities supported by a Zentraly device."""

    if not any(device.supports(capability) for capability in SwitchCapability):
        return []

    entities: list[ZentralySwitch] = []
    endpoints = device.channel_endpoints
    for endpoint in endpoints:
        switch_api = get_platform_api(device, ZentralySwitchApi, endpoint=endpoint)
        entities.extend(
            ZentralySwitch(
                device=device,
                switch_api=switch_api,
                capability=capability,
                channel=endpoint if len(endpoints) > 1 else None,
            )
            for capability in SwitchCapability
            if switch_api.supports(capability)
        )
    return entities


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ZentralyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Zentraly switch entities."""

    parent_entities = _create_switch_entities(
        entry.runtime_data.device,
    )

    if parent_entities:
        async_add_entities(
            parent_entities,
        )

    for subentry_id, child in entry.runtime_data.children.items():
        child_entities = _create_switch_entities(
            child,
        )

        if not child_entities:
            continue

        async_add_entities(
            child_entities,
            config_subentry_id=subentry_id,
        )


class ZentralySwitch(ZentralyEntity, SwitchEntity):
    """Representation of a Zentraly switch."""

    _attr_has_entity_name = True

    def __init__(
        self,
        *,
        device: ZentralyDevice,
        switch_api: ZentralySwitchApi,
        capability: SwitchCapability,
        channel: int | None = None,
    ) -> None:
        """Initialize the Zentraly switch."""

        self._device = device
        self._switch_api = switch_api
        self._capability = capability
        self._endpoint = channel if channel is not None else 1
        self._state_version = 0

        super().__init__(
            device,
            {capability: partial(read_api_value, switch_api, _READ_METHODS[capability])}
            if capability in _READ_METHODS
            else {},
            endpoint=self._endpoint,
            api=switch_api,
            enabled=partial(_read_enabled, device, capability),
        )

        self._attr_unique_id = f"{device.device_id}_{capability.value}"
        self._attr_translation_key = capability.value
        if channel is not None:
            self._attr_unique_id += f"_channel_{channel}"
            self._attr_translation_key += "_channel"
            self._attr_translation_placeholders = {"channel": str(channel)}

        if capability in _CONFIG_CAPABILITIES:
            self._attr_entity_category = EntityCategory.CONFIG

    @property
    @override
    def available(self) -> bool:
        """Return availability independently of a missing attribute value."""
        if (
            self._capability in _OPENTHERM_CAPABILITIES
            and not self._device.opentherm_connected
        ):
            return False
        return super().available

    def _handle_device_state(self) -> None:
        """Invalidate reads when shared availability changes."""
        if not self.available:
            self._state_version += 1

    def _update_availability(
        self,
        connected: bool,
    ) -> None:
        """Update switch availability."""

        if not connected:
            self._attr_available = False
            return

        if (
            self._capability in _OPENTHERM_CAPABILITIES
            and not self._device.opentherm_connected
        ):
            self._attr_available = False
            return

        self._attr_available = True

    @override
    def _handle_state_update(
        self,
        updates: dict[SwitchCapability, Any],
    ) -> None:
        """Handle switch updates received from Zentraly reports."""

        self._update_availability(self._device.connected)

        if not self._attr_available:
            return

        if self._capability not in updates:
            return

        value = updates[self._capability]
        if value is None:
            self._state_version += 1
            self._attr_is_on = None
            return

        if not isinstance(value, bool):
            return

        self._state_version += 1
        self._attr_is_on = value

    @override
    @translate_action_errors
    async def async_turn_on(
        self,
        **kwargs: Any,
    ) -> None:
        """Turn the Zentraly switch on."""

        await self._async_wait_for_refresh()
        success = await self._async_set_state(True)

        if not success:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="action_failed"
            )

        self._attr_is_on = True
        self._update_confirmed({self._capability: True})
        self.async_write_ha_state()

    @override
    @translate_action_errors
    async def async_turn_off(
        self,
        **kwargs: Any,
    ) -> None:
        """Turn the Zentraly switch off."""

        await self._async_wait_for_refresh()
        success = await self._async_set_state(False)

        if not success:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="action_failed"
            )

        self._attr_is_on = False
        self._update_confirmed({self._capability: False})
        self.async_write_ha_state()

    async def _async_set_state(
        self,
        enabled: bool,
    ) -> bool:
        """Set the Zentraly switch state."""

        self._update_availability(self._device.connected)

        if not self._attr_available:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="cannot_connect"
            )

        if self._capability is SwitchCapability.POWER:
            return await self._switch_api.async_set_power(enabled)

        if self._capability is SwitchCapability.CHILD_LOCK:
            return await self._switch_api.async_set_child_lock(enabled)

        if self._capability is SwitchCapability.ALWAYS_ON_DISPLAY:
            return await self._switch_api.async_set_always_on_display(enabled)

        if self._capability is SwitchCapability.ALWAYS_ON_LED:
            return await self._switch_api.async_set_always_on_led(enabled)

        if self._capability is SwitchCapability.DISCONNECT_ON_ERROR:
            return await self._switch_api.async_set_disconnect_on_error(enabled)

        if self._capability is SwitchCapability.COMFORT_MODE:
            return await self._switch_api.async_set_comfort_mode(enabled)

        if self._capability is SwitchCapability.FORCED_MODE:
            return await self._switch_api.async_set_forced_mode(enabled)

        if self._capability is SwitchCapability.TIMER_OFF_ENABLE:
            return await self._switch_api.async_set_timer_off_enable(enabled)

        if self._capability is SwitchCapability.RETURN_TO_CRONO:
            return await self._switch_api.async_set_return_to_crono(enabled)

        if self._capability is SwitchCapability.HIGH_VOLTAGE_PROTECTION:
            return await self._switch_api.async_set_high_voltage_protection(enabled)

        if self._capability is SwitchCapability.LOW_VOLTAGE_PROTECTION:
            return await self._switch_api.async_set_low_voltage_protection(enabled)

        if self._capability is SwitchCapability.HIGH_POWER_PROTECTION:
            return await self._switch_api.async_set_high_power_protection(enabled)

        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="invalid_action"
        )
