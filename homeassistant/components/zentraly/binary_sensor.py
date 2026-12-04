"""Binary sensor platform for Zentraly."""

from functools import partial
from typing import Any, override

from zentraly import BinarySensorCapability, ZentralyBinarySensorApi

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import ZentralyUpdateCoordinator
from .entity import ZentralyEntity, get_platform_api, read_api_value
from .models import ZentralyConfigEntry, ZentralyDevice

PARALLEL_UPDATES = 0

_OPENTHERM_CAPABILITIES = frozenset(
    {
        BinarySensorCapability.OT_HEATING_WATER_ACTIVE,
        BinarySensorCapability.OT_DHW_ENABLED,
        BinarySensorCapability.OT_WINTER_MODE,
    }
)

_DIAGNOSTIC_CAPABILITIES = frozenset(
    {
        BinarySensorCapability.OT_HEATING_WATER_ACTIVE,
        BinarySensorCapability.OT_DHW_ENABLED,
        BinarySensorCapability.OT_WINTER_MODE,
    }
)


_READ_METHODS = {
    BinarySensorCapability.BOILER_ON: "async_get_boiler_on",
    BinarySensorCapability.OT_HEATING_WATER_ACTIVE: "async_get_ot_heating_water_active",
    BinarySensorCapability.OT_DHW_ENABLED: "async_get_ot_dhw_enabled",
    BinarySensorCapability.OT_WINTER_MODE: "async_get_ot_winter_mode",
}


def _read_enabled(device: ZentralyDevice, capability: BinarySensorCapability) -> bool:
    """Keep OpenTherm fields inactive while their transport is unavailable."""
    return capability not in _OPENTHERM_CAPABILITIES or device.opentherm_connected


def prepare_coordinator(
    device: ZentralyDevice, coordinator: ZentralyUpdateCoordinator
) -> None:
    """Prepare public APIs and readers before the corresponding entities load."""
    for endpoint in (1,):
        api = coordinator.add_api(
            ZentralyBinarySensorApi, ZentralyBinarySensorApi(device), endpoint=endpoint
        )
        for capability, method in _READ_METHODS.items():
            if api.supports(capability):
                coordinator.add_reader(
                    capability,
                    getattr(api, method),
                    endpoint=endpoint,
                    enabled=partial(_read_enabled, device, capability),
                )


def _create_binary_sensor_entities(
    device: ZentralyDevice,
) -> list[ZentralyBinarySensor]:
    """Create binary sensor entities supported by a Zentraly device."""

    if not any(device.supports(capability) for capability in BinarySensorCapability):
        return []

    binary_sensor_api = get_platform_api(device, ZentralyBinarySensorApi)

    return [
        ZentralyBinarySensor(
            device=device,
            binary_sensor_api=binary_sensor_api,
            capability=capability,
        )
        for capability in BinarySensorCapability
        if binary_sensor_api.supports(capability)
    ]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ZentralyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Zentraly binary sensor entities."""

    parent_entities = _create_binary_sensor_entities(
        entry.runtime_data.device,
    )

    if parent_entities:
        async_add_entities(
            parent_entities,
        )

    for subentry_id, child in entry.runtime_data.children.items():
        child_entities = _create_binary_sensor_entities(
            child,
        )

        if not child_entities:
            continue

        async_add_entities(
            child_entities,
            config_subentry_id=subentry_id,
        )


class ZentralyBinarySensor(ZentralyEntity, BinarySensorEntity):
    """Representation of a Zentraly binary sensor."""

    _attr_has_entity_name = True

    def __init__(
        self,
        *,
        device: ZentralyDevice,
        binary_sensor_api: ZentralyBinarySensorApi,
        capability: BinarySensorCapability,
    ) -> None:
        """Initialize the Zentraly binary sensor."""

        self._device = device
        self._binary_sensor_api = binary_sensor_api
        self._capability = capability
        self._state_version = 0

        super().__init__(
            device,
            {
                capability: partial(
                    read_api_value, binary_sensor_api, _READ_METHODS[capability]
                )
            }
            if capability in _READ_METHODS
            else {},
            endpoint=1,
            api=binary_sensor_api,
            enabled=partial(_read_enabled, device, capability),
        )

        self._attr_unique_id = f"{device.device_id}_{capability.value}"
        self._attr_translation_key = capability.value

        if capability in _DIAGNOSTIC_CAPABILITIES:
            self._attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    @override
    def available(self) -> bool:
        """Return availability independently of a missing attribute value."""
        return super().available

    def _handle_device_state(self) -> None:
        """Publish shared device state without starting another query."""
        if not self.available or (
            self._capability in _OPENTHERM_CAPABILITIES
            and not self._device.opentherm_connected
        ):
            self._state_version += 1
        if (
            self._capability in _OPENTHERM_CAPABILITIES
            and not self._device.opentherm_connected
        ):
            self._attr_is_on = None

    @override
    def _handle_state_update(
        self,
        updates: dict[BinarySensorCapability, Any],
    ) -> None:
        """Handle binary sensor updates received from Zentraly reports."""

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
