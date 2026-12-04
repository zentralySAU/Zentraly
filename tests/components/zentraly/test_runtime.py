"""Exercise complete parent/child and multichannel runtime through HA."""

from collections.abc import Callable
from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.zentraly import create_device
from homeassistant.components.zentraly.const import DOMAIN
from homeassistant.const import CONF_DEVICE_ID, CONF_MAC
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util


@pytest.mark.usefixtures("mock_device_info")
async def test_gateway_children_keep_independent_state(
    hass: HomeAssistant, mock_api: MagicMock
) -> None:
    """Load every required platform while isolating child reports and polling."""
    device_id = "ZTHG20100000001"
    children = [
        ("ZTTZB0100000001", "4831b7fffec60785"),
        ("ZTTZB0100000002", "4831b7fffec60786"),
    ]
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=device_id,
        data={
            "device_id": device_id,
            "mac": "aabbccddeeff",
            "host": "192.168.1.42",
            "port": 80,
            "password": "password",
        },
        subentries_data=[
            {
                "subentry_type": "device",
                "title": child,
                "unique_id": child,
                "data": {CONF_DEVICE_ID: child, CONF_MAC: mac},
            }
            for child, mac in children
        ],
    )
    entry.add_to_hass(hass)
    mock_api.device_id = device_id
    mock_api.async_validate_password.return_value = entry.data[CONF_MAC]

    async def execute(
        builder: Callable[[int], dict[str, Any]],
    ) -> tuple[int, dict[str, Any]]:
        command = builder(1)
        values = {18: 2100, 1: 2000, 3: 45, 100: 20, 101: 1, 102: 1}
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
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    first, second = [f"climate.{child.lower()}" for child, _ in children]
    assert hass.states.get(first).attributes["temperature"] == 21.0
    assert hass.states.get(second).attributes["temperature"] == 21.0
    listeners = {
        call.args[0]: call.args[1]
        for call in mock_api.add_report_listener.call_args_list
    }
    listeners[children[0][1]](
        [{"mac": children[0][1], "ep": 1, "cluster": 65513, "id": 18, "val": 2250}]
    )
    assert hass.states.get(first).attributes["temperature"] == 22.5
    assert hass.states.get(second).attributes["temperature"] == 21.0
    mock_api.async_execute_command.reset_mock()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=5))
    await hass.async_block_till_done(wait_background_tasks=True)
    mock_api.async_execute_command.assert_not_awaited()
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert mock_api.add_report_listener.return_value.call_count == 3


@pytest.mark.usefixtures("mock_device_info")
async def test_multichannel_runtime(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """Initial reads and reports retain endpoint identity across all platforms."""
    device_id = "ZTIKD0100000001"
    hass.config_entries.async_update_entry(
        mock_config_entry,
        unique_id=device_id,
        data={**mock_config_entry.data, CONF_DEVICE_ID: device_id},
    )
    mock_api.device_id = device_id

    async def execute(
        builder: Callable[[int], dict[str, Any]],
    ) -> tuple[int, dict[str, Any]]:
        command = builder(1)
        return 1, {
            "cmd": command["cmd"],
            "rid": 1,
            "status": 200,
            "attrs": [
                {"id": attr["id"], "val": 0} for attr in command.get("attrs", [])
            ],
        }

    mock_api.async_execute_command.side_effect = execute
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    first = f"switch.{device_id.lower()}_power_channel_1"
    second = f"switch.{device_id.lower()}_power_channel_2"
    assert hass.states.get(first).state == "off"
    assert hass.states.get(second).state == "off"
    listener = mock_api.add_report_listener.call_args.args[1]
    listener(
        [
            {
                "mac": mock_config_entry.data[CONF_MAC],
                "ep": 2,
                "cluster": 65006,
                "id": 0,
                "val": 1,
            }
        ]
    )
    assert hass.states.get(first).state == "off"
    assert hass.states.get(second).state == "on"
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("device_id", "parent_id"),
    [("ZTHG20100000001", None), ("ZTTZB0100000001", "gateway-registry-id")],
)
async def test_missing_versions_preserve_device_reachability(
    mock_api: MagicMock, device_id: str, parent_id: str | None
) -> None:
    """The published metadata fix also applies to HA devices sharing a gateway."""
    gateway = create_device(mock_api, "ZTHG20100000001", "aabbccddeeff")
    device = create_device(
        mock_api, device_id, "4831b7fffec60785", via_device_id=parent_id
    )
    mock_api.async_execute_command.return_value = None
    versions = await device.async_get_device_info()
    assert versions.firmware_version is None
    assert versions.hardware_version is None
    assert device.available
    assert gateway.available
    assert mock_api.connected
