"""Button platform for Zentraly."""

from collections.abc import Awaitable, Callable
from typing import override

from zentraly import ButtonCapability, ZentralyButtonApi

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .actions import translate_action_errors
from .const import DOMAIN
from .coordinator import ZentralyUpdateCoordinator
from .entity import ZentralyEntity, get_platform_api
from .models import ZentralyConfigEntry, ZentralyDevice

PARALLEL_UPDATES = 1

_OPENTHERM_CAPABILITIES = frozenset(
    {
        ButtonCapability.RESET_BOILER,
    }
)

_CONFIG_CAPABILITIES = frozenset(
    {
        ButtonCapability.RESET_DEVICE,
        ButtonCapability.RESET_BOILER,
    }
)


def prepare_coordinator(
    device: ZentralyDevice, coordinator: ZentralyUpdateCoordinator
) -> None:
    """Keep action prerequisites current without invoking an action."""
    coordinator.add_api(ZentralyButtonApi, ZentralyButtonApi(device))
    if device.supports(ButtonCapability.RESET_BOILER):

        async def read() -> None:
            return None

        coordinator.add_reader(ButtonCapability.RESET_BOILER, read)


def _create_button_entities(
    device: ZentralyDevice,
    refresh: Callable[[], Awaitable[None]],
) -> list[ButtonEntity]:
    """Create button entities supported by a Zentraly device."""

    button_api = get_platform_api(device, ZentralyButtonApi)

    entities: list[ButtonEntity] = [
        ZentralyButton(
            device=device,
            button_api=button_api,
            capability=capability,
        )
        for capability in ButtonCapability
        if button_api.supports(capability)
    ]

    if device.supports_device_info:
        entities.append(ZentralyRefreshDeviceInfoButton(device, refresh))
    return entities


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ZentralyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Zentraly button entities."""

    parent_entities = _create_button_entities(
        entry.runtime_data.device,
        entry.runtime_data.device_info_refresh[entry.runtime_data.device.device_id],
    )

    if parent_entities:
        async_add_entities(
            parent_entities,
        )

    for subentry_id, child in entry.runtime_data.children.items():
        child_entities = _create_button_entities(
            child,
            entry.runtime_data.device_info_refresh[child.device_id],
        )

        if not child_entities:
            continue

        async_add_entities(
            child_entities,
            config_subentry_id=subentry_id,
        )


class ZentralyButton(ZentralyEntity, ButtonEntity):
    """Representation of a Zentraly button."""

    _attr_has_entity_name = True

    def __init__(
        self,
        *,
        device: ZentralyDevice,
        button_api: ZentralyButtonApi,
        capability: ButtonCapability,
    ) -> None:
        """Initialize the Zentraly button."""

        super().__init__(device, {})
        self._button_api = button_api
        self._capability = capability

        self._attr_unique_id = f"{device.device_id}_{capability.value}"
        self._attr_translation_key = capability.value

        if capability in _CONFIG_CAPABILITIES:
            self._attr_entity_category = EntityCategory.CONFIG

    @property
    @override
    def available(self) -> bool:
        """Return whether the button is available."""

        if not super().available:
            return False

        if (
            self._capability in _OPENTHERM_CAPABILITIES
            and not self._device.opentherm_connected
        ):
            return False

        return True

    @override
    @translate_action_errors
    async def async_press(self) -> None:
        """Handle the button press."""

        await self._async_wait_for_refresh()
        if not self.available:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="cannot_connect"
            )

        if self._capability is ButtonCapability.RESET_DEVICE:
            success = await self._button_api.async_reset_device()
            if not success:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="action_failed"
                )
            return

        if self._capability is ButtonCapability.RESET_BOILER:
            success = await self._button_api.async_reset_boiler()
            if not success:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="action_failed"
                )


class ZentralyRefreshDeviceInfoButton(ZentralyEntity, ButtonEntity):
    """Read device versions on demand without periodic metadata polling."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "refresh_device_info"

    def __init__(
        self, device: ZentralyDevice, refresh: Callable[[], Awaitable[None]]
    ) -> None:
        """Initialize the diagnostic action for a parent or child."""
        super().__init__(device, {})
        self._refresh = refresh
        self._attr_unique_id = f"{device.device_id}_refresh_device_info"
        self._attr_device_info = device.device_info

    @property
    @override
    def available(self) -> bool:
        """Require a connected device for the action."""
        return super().available

    @override
    @translate_action_errors
    async def async_press(self) -> None:
        """Refresh versions and report partial failures."""
        await self._refresh()
