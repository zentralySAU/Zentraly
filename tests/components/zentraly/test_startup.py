"""Regression tests for initial reads, identity errors and reconnection."""

import asyncio
from collections.abc import Callable, Generator
from ipaddress import ip_address
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from zentraly import ClimateCapability, ZentralyDeviceInfo

from homeassistant import config_entries
from homeassistant.components.climate import ATTR_CURRENT_TEMPERATURE
from homeassistant.components.zentraly.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    ATTR_TEMPERATURE,
    CONF_HOST,
    CONF_MAC,
    CONF_PORT,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .conftest import DEVICE_ID, ENTITY_ID, HOST, MAC, PORT


@pytest.fixture(autouse=True)
def climate_platform(
    mock_api: MagicMock, mock_climate_api: MagicMock, mock_device_info: AsyncMock
) -> Generator[None]:
    """Load the thermostat platform while exercising the real entry setup."""
    with patch(
        "homeassistant.components.zentraly.get_device_platforms",
        return_value=frozenset({Platform.CLIMATE}),
    ):
        yield


async def test_initial_state_before_entity_registration(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_climate_api: MagicMock,
) -> None:
    """Read before adding climate and preserve reports received during that read."""
    started = asyncio.Event()
    release = asyncio.Event()

    async def read() -> float:
        started.set()
        await release.wait()
        return 19.0

    mock_climate_api.async_get_current_temperature.side_effect = read
    setup = hass.async_create_task(
        hass.config_entries.async_setup(mock_config_entry.entry_id)
    )
    await started.wait()
    try:
        assert hass.states.get(ENTITY_ID) is None
        mock_climate_api.add_state_listener.call_args.args[0](
            {ClimateCapability.LOCAL_TEMPERATURE: 22.0}
        )
    finally:
        release.set()
    assert await setup
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY_ID)
    assert state.state == "heat"
    assert state.attributes[ATTR_CURRENT_TEMPERATURE] == 22.0
    assert state.attributes[ATTR_TEMPERATURE] == 21.0
    mock_climate_api.async_get_current_temperature.assert_awaited_once_with()


async def test_setup_retries_when_persistent_connection_times_out(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: MagicMock,
    mock_climate_api: MagicMock,
) -> None:
    """A missing connection retries setup and releases listeners and transport."""
    mock_api.connected = False
    with patch("homeassistant.components.zentraly.coordinator.CONNECTION_TIMEOUT", 0):
        assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_config_entry.error_reason_translation_key == "setup_cannot_connect"
    assert hass.states.get(ENTITY_ID) is None
    mock_climate_api.async_get_current_temperature.assert_not_awaited()
    mock_climate_api.add_state_listener.return_value.assert_called_once_with()
    mock_api.async_disconnect.assert_awaited_once_with()
    mock_api.connected = True
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == "heat"
    mock_climate_api.async_get_current_temperature.assert_awaited_once_with()


async def test_setup_retries_when_connection_drops_before_initial_read(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: MagicMock,
    mock_climate_api: MagicMock,
    connection_state: Callable[[bool], None],
) -> None:
    """A brief connection cannot complete setup without the initial state read."""
    hass.config_entries.async_update_entry(mock_config_entry, pref_disable_polling=True)
    mock_api.connected = False

    def subscribe(listener: Callable[[bool], None]) -> MagicMock:
        hass.loop.call_soon(connection_state, True)
        hass.loop.call_soon(connection_state, False)
        return MagicMock()

    mock_api.add_connection_state_listener.side_effect = subscribe
    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_config_entry.error_reason_translation_key == "setup_cannot_connect"
    assert hass.states.get(ENTITY_ID) is None
    mock_climate_api.async_get_current_temperature.assert_not_awaited()
    mock_api.async_disconnect.assert_awaited_once_with()

    mock_api.add_connection_state_listener.side_effect = None
    mock_api.connected = True
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == "heat"
    mock_climate_api.async_get_current_temperature.assert_awaited_once_with()


async def test_setup_unexpected_mac(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """A different MAC fails setup without retrying or replacing the identity."""
    mock_api.async_validate_password.return_value = "001122334455"
    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_config_entry.data[CONF_MAC] == MAC
    assert mock_config_entry.error_reason_translation_key == "unexpected_device"
    mock_api.async_connect.assert_not_awaited()


async def test_setup_and_reconnect_without_versions(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_device_info: AsyncMock,
    connection_state: Callable[[bool], None],
    device_registry: dr.DeviceRegistry,
) -> None:
    """Missing metadata never prevents a new device from loading or reconnecting."""
    mock_device_info.return_value = ZentralyDeviceInfo()
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert mock_config_entry.state is ConfigEntryState.LOADED
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, DEVICE_ID), mock_config_entry.entry_id
    )
    assert device.sw_version is None
    assert device.hw_version is None
    connection_state(False)
    connection_state(True)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(ENTITY_ID).state == "heat"
    assert mock_device_info.await_count == 2


@pytest.mark.parametrize(
    ("host", "port"),
    [
        pytest.param("192.168.1.99", PORT, id="new-address"),
        pytest.param(HOST, PORT + 1, id="new-port"),
        pytest.param(HOST, PORT, id="unchanged-endpoint"),
    ],
)
async def test_zeroconf_recovery_after_identity_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: MagicMock,
    device_registry: dr.DeviceRegistry,
    host: str,
    port: int,
) -> None:
    """Only a corrected endpoint reloads an entry stopped by an unexpected MAC."""
    mock_api.async_validate_password.return_value = "001122334455"
    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    mock_api.async_validate_password.return_value = MAC
    mock_api.async_validate_password.reset_mock()
    address = ip_address(host)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ZEROCONF},
        data=ZeroconfServiceInfo(
            ip_address=address,
            ip_addresses=[address],
            hostname=f"{DEVICE_ID}.local.",
            name=f"{DEVICE_ID}._zentraly._tcp.local.",
            port=port,
            properties={},
            type="_zentraly._tcp.local.",
        ),
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_config_entry.data[CONF_MAC] == MAC
    assert mock_config_entry.data[CONF_HOST] == host
    assert mock_config_entry.data[CONF_PORT] == port
    expected_calls = int((host, port) != (HOST, PORT))
    assert mock_api.async_validate_password.await_count == expected_calls
    assert len(hass.states.async_all()) == expected_calls
    assert (
        len(
            dr.async_entries_for_config_entry(
                device_registry, mock_config_entry.entry_id
            )
        )
        == expected_calls
    )


async def test_identity_recovery_uses_existing_reload_listener(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """An existing listener owns recovery without a second scheduled reload."""
    mock_api.async_validate_password.return_value = "001122334455"
    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    listener = AsyncMock()
    remove = mock_config_entry.add_update_listener(listener)
    address = ip_address("192.168.1.99")
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_ZEROCONF},
            data=ZeroconfServiceInfo(
                ip_address=address,
                ip_addresses=[address],
                hostname=f"{DEVICE_ID}.local.",
                name=f"{DEVICE_ID}._zentraly._tcp.local.",
                port=PORT,
                properties={},
                type="_zentraly._tcp.local.",
            ),
        )
        await hass.async_block_till_done()
        assert result["reason"] == "already_configured"
        listener.assert_awaited_once_with(hass, mock_config_entry)
        reload.assert_not_called()
    remove()
