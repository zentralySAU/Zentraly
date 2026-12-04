"""Sensor platform for Zentraly."""

from functools import partial
from typing import Any, override

from zentraly import SensorCapability, ZentralyOutputType, ZentralySensorApi

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import (
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfPressure,
    UnitOfTemperature,
    UnitOfVolumeFlowRate,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import ZentralyUpdateCoordinator
from .entity import ZentralyEntity, get_platform_api, read_api_value
from .models import ZentralyConfigEntry, ZentralyDevice

PARALLEL_UPDATES = 0

_OPENTHERM_CAPABILITIES = frozenset(
    {
        SensorCapability.ERROR_ID,
        SensorCapability.CH_SETPOINT,
        SensorCapability.MODULATION_LEVEL,
        SensorCapability.CH_WATER_PRESSURE,
        SensorCapability.DHW_FLOW_RATE,
        SensorCapability.FEED_TEMPERATURE,
        SensorCapability.DHW_TEMPERATURE,
        SensorCapability.DHW_SETPOINT,
    }
)

_DIAGNOSTIC_CAPABILITIES = frozenset(
    {
        SensorCapability.ERROR_ID,
        SensorCapability.OUTPUT_TYPE,
        SensorCapability.RSSI,
        SensorCapability.WIFI_SIGNAL_POWER,
        SensorCapability.BATTERY_LEVEL,
        SensorCapability.CH_SETPOINT,
        SensorCapability.MODULATION_LEVEL,
        SensorCapability.CH_WATER_PRESSURE,
        SensorCapability.DHW_FLOW_RATE,
        SensorCapability.FEED_TEMPERATURE,
        SensorCapability.DHW_TEMPERATURE,
        SensorCapability.DHW_SETPOINT,
    }
)

_REPORT_ONLY_CAPABILITIES = frozenset(
    {
        SensorCapability.RSSI,
    }
)


_READ_METHODS = {
    SensorCapability.OUTPUT_TYPE: "async_get_output_type",
    SensorCapability.ERROR_ID: "async_get_error_id",
    SensorCapability.WIFI_SIGNAL_POWER: "async_get_wifi_signal_power",
    SensorCapability.VOLTAGE: "async_get_voltage",
    SensorCapability.CURRENT: "async_get_current",
    SensorCapability.POWER: "async_get_power",
    SensorCapability.DAILY_ENERGY: "async_get_daily_energy",
    SensorCapability.CH_SETPOINT: "async_get_ch_setpoint",
    SensorCapability.MODULATION_LEVEL: "async_get_modulation_level",
    SensorCapability.CH_WATER_PRESSURE: "async_get_ch_water_pressure",
    SensorCapability.DHW_FLOW_RATE: "async_get_dhw_flow_rate",
    SensorCapability.FEED_TEMPERATURE: "async_get_feed_temperature",
    SensorCapability.DHW_TEMPERATURE: "async_get_dhw_temperature",
    SensorCapability.DHW_SETPOINT: "async_get_dhw_setpoint",
    SensorCapability.BATTERY_LEVEL: "async_get_battery_level",
}


def _read_enabled(device: ZentralyDevice, capability: SensorCapability) -> bool:
    """Keep OpenTherm fields inactive while their transport is unavailable."""
    return capability not in _OPENTHERM_CAPABILITIES or device.opentherm_connected


def prepare_coordinator(
    device: ZentralyDevice, coordinator: ZentralyUpdateCoordinator
) -> None:
    """Prepare public APIs and readers before the corresponding entities load."""
    for endpoint in (1,):
        api = coordinator.add_api(
            ZentralySensorApi, ZentralySensorApi(device), endpoint=endpoint
        )
        for capability, method in _READ_METHODS.items():
            if api.supports(capability) and not (
                device.via_device_id is not None
                and capability is SensorCapability.WIFI_SIGNAL_POWER
            ):
                coordinator.add_reader(
                    capability,
                    getattr(api, method),
                    endpoint=endpoint,
                    enabled=partial(_read_enabled, device, capability),
                )


def _create_sensor_entities(
    device: ZentralyDevice,
) -> list[ZentralySensor]:
    """Create sensor entities supported by a Zentraly device."""

    if not any(device.supports(capability) for capability in SensorCapability):
        return []

    sensor_api = get_platform_api(device, ZentralySensorApi)

    return [
        ZentralySensor(
            device=device,
            sensor_api=sensor_api,
            capability=capability,
        )
        for capability in SensorCapability
        if sensor_api.supports(capability)
        and not (
            device.via_device_id is not None
            and capability is SensorCapability.WIFI_SIGNAL_POWER
        )
    ]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ZentralyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Zentraly sensor entities."""

    parent_entities = _create_sensor_entities(
        entry.runtime_data.device,
    )

    if parent_entities:
        async_add_entities(
            parent_entities,
        )

    entity_registry = er.async_get(hass)
    for subentry_id, child in entry.runtime_data.children.items():
        if entity_id := entity_registry.async_get_entity_id(
            "sensor", DOMAIN, f"{child.device_id}_wifi_signal_power"
        ):
            registry_entry = entity_registry.entities[entity_id]
            if (
                registry_entry.config_entry_id == entry.entry_id
                and registry_entry.config_subentry_id == subentry_id
            ):
                entity_registry.async_remove(entity_id)

        child_entities = _create_sensor_entities(
            child,
        )

        if not child_entities:
            continue

        async_add_entities(
            child_entities,
            config_subentry_id=subentry_id,
        )


class ZentralySensor(ZentralyEntity, SensorEntity):
    """Representation of a Zentraly sensor."""

    _attr_has_entity_name = True

    def __init__(
        self,
        *,
        device: ZentralyDevice,
        sensor_api: ZentralySensorApi,
        capability: SensorCapability,
    ) -> None:
        """Initialize the Zentraly sensor."""

        self._device = device
        self._sensor_api = sensor_api
        self._capability = capability
        self._state_version = 0

        super().__init__(
            device,
            {capability: partial(read_api_value, sensor_api, _READ_METHODS[capability])}
            if capability in _READ_METHODS
            else {},
            endpoint=1,
            api=sensor_api,
            enabled=partial(_read_enabled, device, capability),
        )

        self._attr_unique_id = f"{device.device_id}_{capability.value}"
        self._attr_translation_key = capability.value

        if capability in _DIAGNOSTIC_CAPABILITIES:
            self._attr_entity_category = EntityCategory.DIAGNOSTIC

        if capability in (
            SensorCapability.RSSI,
            SensorCapability.WIFI_SIGNAL_POWER,
        ):
            self._attr_device_class = SensorDeviceClass.SIGNAL_STRENGTH
            self._attr_native_unit_of_measurement = SIGNAL_STRENGTH_DECIBELS_MILLIWATT

        elif capability is SensorCapability.BATTERY_LEVEL:
            self._attr_device_class = SensorDeviceClass.BATTERY
            self._attr_native_unit_of_measurement = PERCENTAGE

        elif capability is SensorCapability.OUTPUT_TYPE:
            self._attr_device_class = SensorDeviceClass.ENUM
            self._attr_options = [
                output_type.value for output_type in ZentralyOutputType
            ]

        elif capability is SensorCapability.VOLTAGE:
            self._attr_device_class = SensorDeviceClass.VOLTAGE
            self._attr_native_unit_of_measurement = UnitOfElectricPotential.VOLT

        elif capability is SensorCapability.CURRENT:
            self._attr_device_class = SensorDeviceClass.CURRENT
            self._attr_native_unit_of_measurement = UnitOfElectricCurrent.AMPERE

        elif capability is SensorCapability.POWER:
            self._attr_device_class = SensorDeviceClass.POWER
            self._attr_native_unit_of_measurement = UnitOfPower.WATT

        elif capability is SensorCapability.DAILY_ENERGY:
            self._attr_device_class = SensorDeviceClass.ENERGY
            self._attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR

        elif capability in (
            SensorCapability.CH_SETPOINT,
            SensorCapability.FEED_TEMPERATURE,
            SensorCapability.DHW_TEMPERATURE,
            SensorCapability.DHW_SETPOINT,
        ):
            self._attr_device_class = SensorDeviceClass.TEMPERATURE
            self._attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS

        elif capability is SensorCapability.MODULATION_LEVEL:
            self._attr_native_unit_of_measurement = PERCENTAGE

        elif capability is SensorCapability.CH_WATER_PRESSURE:
            self._attr_device_class = SensorDeviceClass.PRESSURE
            self._attr_native_unit_of_measurement = UnitOfPressure.BAR

        elif capability is SensorCapability.DHW_FLOW_RATE:
            self._attr_native_unit_of_measurement = (
                UnitOfVolumeFlowRate.LITERS_PER_MINUTE
            )

    @property
    @override
    def available(self) -> bool:
        """Return availability independently of a missing attribute value."""
        return super().available

    def _handle_device_state(self) -> None:
        """Publish shared device state without starting another query."""
        if (
            not self.available
            or self._capability is SensorCapability.OUTPUT_TYPE
            or (
                self._capability in _OPENTHERM_CAPABILITIES
                and not self._device.opentherm_connected
            )
        ):
            self._state_version += 1
        if (
            self._capability in _OPENTHERM_CAPABILITIES
            and not self._device.opentherm_connected
        ):
            self._attr_native_value = None
        if self._capability is SensorCapability.OUTPUT_TYPE:
            value = self._device.output_type
            self._attr_native_value = value.value if value is not None else None

    @override
    def _handle_state_update(
        self,
        updates: dict[SensorCapability, Any],
    ) -> None:
        """Handle sensor state updates received from Zentraly reports."""

        if self._capability not in updates:
            return

        value = updates[self._capability]
        if value is None:
            self._state_version += 1
            self._attr_native_value = None
            return

        if self._capability is SensorCapability.OUTPUT_TYPE:
            if not isinstance(value, ZentralyOutputType):
                return

            self._state_version += 1
            self._attr_native_value = value.value
            return

        if self._capability in _OPENTHERM_CAPABILITIES:
            if not self._device.opentherm_connected:
                self._state_version += 1
                self._attr_native_value = None
                return

        if not isinstance(value, int | float):
            return

        self._state_version += 1
        self._attr_native_value = value
