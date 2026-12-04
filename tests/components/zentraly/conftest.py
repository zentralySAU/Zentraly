"""Fixtures for Zentraly tests."""

import asyncio
from collections.abc import AsyncIterator, Callable, Generator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import aiohttp
import pytest
from pytest_homeassistant.common import MockConfigEntry
from zentraly import (
    ClimateOperationMode,
    DeviceModel,
    ZentralyDeviceInfo,
    get_device_commands,
)
from zentraly.connection import ZentralyConnection

from homeassistant.components.zentraly.const import DOMAIN
from homeassistant.components.zentraly.models import ZentralyDevice
from homeassistant.const import (
    CONF_DEVICE_ID,
    CONF_HOST,
    CONF_MAC,
    CONF_PASSWORD,
    CONF_PORT,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .helpers import periodic_polling, state_entity  # noqa: F401


@pytest.fixture
async def transport() -> AsyncIterator[tuple[ZentralyConnection, MagicMock]]:
    """Open transport loops with a controlled WebSocket."""
    incoming: asyncio.Queue[aiohttp.WSMessage] = asyncio.Queue()

    async def receive() -> AsyncIterator[aiohttp.WSMessage]:
        while True:
            yield await incoming.get()

    websocket = MagicMock(spec=aiohttp.ClientWebSocketResponse)
    websocket.closed = False
    websocket.send_json = AsyncMock()
    websocket.close = AsyncMock()
    websocket.__aiter__.side_effect = receive
    session = MagicMock(spec=aiohttp.ClientSession)
    session.ws_connect = AsyncMock(return_value=websocket)
    session.close = AsyncMock()
    connection = ZentralyConnection("192.168.1.42", 80, session=session)
    await connection.async_connect()
    try:
        yield connection, websocket
    finally:
        await connection.async_disconnect()


@pytest.fixture
def platform_device() -> MagicMock:
    """Return a connected device for isolated platform behavior tests."""
    device = MagicMock(spec=ZentralyDevice)
    device.device_id = "ZTTIN0100000631"
    device.connected = True
    device.coordinator = None
    device.capability_enabled.return_value = True
    device.opentherm_connected = True
    return device


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Mock setting up a Zentraly config entry."""

    with patch(
        "homeassistant.components.zentraly.async_setup_entry",
        return_value=None,
    ) as mock_setup:
        yield mock_setup


DEVICE_ID = "ZTTIN0100000631"
MAC = "dcda0c58c8d8"
HOST = "192.168.1.42"
PORT = 12345
PASSWORD = "ABC123"
ENTITY_ID = "climate.zttin0100000631"


@pytest.fixture
def mock_config_entry(
    hass: HomeAssistant, request: pytest.FixtureRequest
) -> MockConfigEntry:
    """Return a registered thermostat config entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DEVICE_ID,
        pref_disable_polling=getattr(request, "param", False),
        data={
            CONF_HOST: HOST,
            CONF_PORT: PORT,
            CONF_DEVICE_ID: DEVICE_ID,
            CONF_PASSWORD: PASSWORD,
            CONF_MAC: MAC,
        },
    )
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
def mock_api_class() -> Generator[MagicMock]:
    """Mock the library client where the integration uses it."""
    with (
        patch(
            "homeassistant.components.zentraly.ZentralyApi", autospec=True
        ) as api_class,
        patch(
            "homeassistant.components.zentraly.config_flow.ZentralyApi", new=api_class
        ),
    ):
        yield api_class


@pytest.fixture
def mock_api(mock_api_class: MagicMock) -> MagicMock:
    """Return a connected library client."""
    api = mock_api_class.return_value
    api.device_id = DEVICE_ID
    api.host = HOST
    api.port = PORT
    api.connected = True
    api.async_validate_password.return_value = MAC
    return api


@pytest.fixture
def mock_climate_api() -> Generator[MagicMock]:
    """Return the public climate API with representative thermostat readings."""
    with patch(
        "homeassistant.components.zentraly.climate.ZentralyClimateApi", autospec=True
    ) as api_class:
        api = api_class.return_value
        commands = get_device_commands(DeviceModel.ZTTIN)
        api.configuration = commands.climate_configuration
        api.supports.side_effect = commands.capabilities.__contains__
        api.async_get_humidity.return_value = 45.0
        api.async_get_current_temperature.return_value = 19.0
        api.async_get_target_temperature.return_value = 21.0
        api.async_get_operation_mode.return_value = ClimateOperationMode.MANUAL
        api.async_get_heat_demand.return_value = False
        api.async_set_target_temperature.return_value = True
        api.async_set_operation_mode.return_value = True

        async def set_temperature(value: float) -> bool:
            if api.async_set_target_temperature.return_value is True:
                api.async_get_target_temperature.return_value = value
                api.async_get_operation_mode.return_value = ClimateOperationMode.MANUAL
            return api.async_set_target_temperature.return_value

        async def set_mode(value: ClimateOperationMode) -> bool:
            if api.async_set_operation_mode.return_value is True:
                api.async_get_operation_mode.return_value = value
            return api.async_set_operation_mode.return_value

        api.async_set_target_temperature.side_effect = set_temperature
        api.async_set_operation_mode.side_effect = set_mode
        yield api


@pytest.fixture
def mock_device_info() -> Generator[AsyncMock]:
    """Mock the inherited public library metadata method."""
    with patch(
        "homeassistant.components.zentraly.models.ZentralyDevice.async_get_device_info",
        return_value=ZentralyDeviceInfo("1.0", "2.0"),
    ) as read_info:
        yield read_info


@pytest.fixture
def connection_state(mock_api: MagicMock) -> Callable[[bool], None]:
    """Deliver a library connection event to all registered listeners."""

    def notify(connected: bool) -> None:
        mock_api.connected = connected
        for listener in mock_api.add_connection_state_listener.call_args_list:
            listener.args[0](connected)

    return notify


@pytest.fixture
async def setup_integration(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: MagicMock,
    mock_climate_api: MagicMock,
    mock_device_info: AsyncMock,
) -> AsyncIterator[None]:
    """Load the integration and its real climate platform through Home Assistant."""
    with patch(
        "homeassistant.components.zentraly.get_device_platforms",
        return_value=frozenset({Platform.CLIMATE}),
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        yield


@pytest.fixture
async def independent_platform(
    hass: HomeAssistant,
    request: pytest.FixtureRequest,
    mock_config_entry: MockConfigEntry,
    mock_api: MagicMock,
    mock_device_info: AsyncMock,
    periodic_polling: bool,  # noqa: F811
) -> AsyncIterator[str]:
    """Load one real platform and library API, mocking only protocol transport."""
    platform, capability = request.param
    device_id = "ZTTWZ0100000001"
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={**mock_config_entry.data, CONF_DEVICE_ID: device_id},
        unique_id=device_id,
    )
    mock_api.device_id = device_id

    async def execute(
        builder: Callable[[int], dict[str, Any]],
    ) -> tuple[int, dict[str, Any]]:
        command = builder(1)
        values = {100: 20, 101: 1, 102: 1, 1000: 1, 10001: 1, 18: 2100}
        return 1, {
            "cmd": command["cmd"],
            "rid": 1,
            "status": 200,
            "attrs": [
                {"id": attr["id"], "val": values.get(attr["id"], 1)}
                for attr in command.get("attrs", [])
            ],
        }

    mock_api.async_execute_command.side_effect = execute
    with (
        patch(
            "homeassistant.components.zentraly.get_device_platforms",
            return_value=frozenset({platform}),
        ),
        patch(
            "homeassistant.components.zentraly.models.ZentralyDevice.supports_periodic_polling",
            new_callable=PropertyMock,
            return_value=periodic_polling,
        ),
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        assert {state.domain for state in hass.states.async_all()} == {platform}
        entity_id = er.async_get(hass).async_get_entity_id(
            platform,
            DOMAIN,
            device_id if platform is Platform.CLIMATE else f"{device_id}_{capability}",
        )
        assert entity_id is not None
        yield entity_id
