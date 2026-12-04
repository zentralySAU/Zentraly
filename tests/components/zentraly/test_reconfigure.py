"""Reconfigure a connection while preserving the gateway and child identities."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from zentraly import ZentralyAuthenticationError, ZentralyConnectionError

from homeassistant import config_entries
from homeassistant.components.zentraly import _async_reload_entry
from homeassistant.components.zentraly.const import DOMAIN
from homeassistant.const import CONF_HOST, CONF_MAC, CONF_PASSWORD, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr

from .conftest import DEVICE_ID, ENTITY_ID, HOST, MAC, PASSWORD
from .test_config_flow import _zeroconf_info
from .test_init import CHILD_DEVICE_ID, CHILD_MAC, _parent_entry

NEW_HOST = "192.168.1.99"


@pytest.fixture
def reconfigure_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Return a configured parent with its existing child identity."""
    entry = _parent_entry(
        subentries_data=[
            {
                "subentry_type": "device",
                "title": "Boiler",
                "unique_id": CHILD_DEVICE_ID,
                "data": {"device_id": CHILD_DEVICE_ID, CONF_MAC: CHILD_MAC},
            }
        ]
    )
    entry.add_to_hass(hass)
    return entry


@pytest.fixture(params=[False, True])
def reload_listener(
    reconfigure_entry: MockConfigEntry, request: pytest.FixtureRequest
) -> Generator[None]:
    """Exercise entries with and without an installed update listener."""
    remove = (
        reconfigure_entry.add_update_listener(_async_reload_entry)
        if request.param
        else lambda: None
    )
    yield
    remove()


@pytest.mark.usefixtures("reload_listener")
@pytest.mark.parametrize("host", [NEW_HOST, HOST])
async def test_reconfigure_preserves_identity(
    hass: HomeAssistant,
    mock_api: MagicMock,
    mock_api_class: MagicMock,
    reconfigure_entry: MockConfigEntry,
    host: str,
) -> None:
    """Changing or confirming an address reloads once without replacing children."""
    entry = reconfigure_entry
    original = dict(entry.data)
    subentries = dict(entry.subentries)
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {}
    with patch.object(hass.config_entries, "async_reload", return_value=True) as reload:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: host}
        )
        await hass.async_block_till_done()
        reload.assert_awaited_once_with(entry.entry_id)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == original | {CONF_HOST: host, CONF_PORT: 80}
    assert entry.subentries == subentries
    assert entry.unique_id == original["device_id"]
    assert mock_api_class.call_args.kwargs[CONF_HOST] == host
    assert mock_api_class.call_args.kwargs[CONF_PORT] == 80
    assert mock_api_class.call_args.kwargs[CONF_PASSWORD] == PASSWORD
    mock_api.async_validate_password.assert_awaited_once_with()


@pytest.mark.parametrize(
    ("host", "failure", "mac", "errors", "calls"),
    [
        ("http://192.168.1.99", None, MAC, {CONF_HOST: "invalid_host"}, 0),
        (NEW_HOST, ZentralyConnectionError(), MAC, {"base": "cannot_connect"}, 1),
        (NEW_HOST, ZentralyAuthenticationError(), MAC, {"base": "invalid_auth"}, 1),
        (NEW_HOST, None, "001122334455", {"base": "wrong_device"}, 1),
    ],
)
async def test_reconfigure_error_recovery(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: MagicMock,
    host: str,
    failure: Exception | None,
    mac: str,
    errors: dict[str, str],
    calls: int,
) -> None:
    """Failed address changes preserve entry data and allow a corrected retry."""
    original = dict(mock_config_entry.data)
    mock_api.async_validate_password.side_effect = failure
    mock_api.async_validate_password.return_value = mac
    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: host}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == errors
    assert mock_config_entry.data == original
    assert mock_api.async_validate_password.await_count == calls
    mock_api.async_validate_password.side_effect = None
    mock_api.async_validate_password.return_value = MAC
    with patch.object(hass.config_entries, "async_reload", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: NEW_HOST}
        )
        await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data == original | {CONF_HOST: NEW_HOST, CONF_PORT: 80}


@pytest.mark.usefixtures("mock_api")
async def test_reconfigure_invalid_stored_password(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_api_class: MagicMock
) -> None:
    """Invalid stored credentials can be corrected through reauthentication."""
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, CONF_PASSWORD: "invalid"}
    )
    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: NEW_HOST}
    )
    assert result["errors"] == {"base": "invalid_password_format"}
    mock_api_class.assert_not_called()
    assert mock_config_entry.data[CONF_HOST] == HOST
    reconfigure_id = result["flow_id"]
    with patch.object(hass.config_entries, "async_reload", return_value=True):
        reauth = await mock_config_entry.start_reauth_flow(hass)
        reauth = await hass.config_entries.flow.async_configure(
            reauth["flow_id"], {CONF_PASSWORD: PASSWORD}
        )
        await hass.async_block_till_done()
        assert reauth["reason"] == "reauth_successful"
        result = await hass.config_entries.flow.async_configure(
            reconfigure_id, {CONF_HOST: NEW_HOST}
        )
        await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data[CONF_HOST] == NEW_HOST


@pytest.mark.usefixtures("setup_integration")
async def test_reconfigure_loaded_entry_and_rediscovery(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api_class: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """A real reload keeps device/entity identities and subsequent discovery updates."""
    registry = device_registry
    device = registry.async_get_device_by_identifier(
        (DOMAIN, DEVICE_ID), mock_config_entry.entry_id
    )
    original_id = device.id
    original_unique_id = mock_config_entry.unique_id
    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: NEW_HOST}
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert result["reason"] == "reconfigure_successful"
    assert mock_api_class.call_args.kwargs[CONF_HOST] == NEW_HOST
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_ZEROCONF},
        data=_zeroconf_info(host="192.168.1.100", port=80),
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert result["reason"] == "already_configured"
    assert mock_api_class.call_args.kwargs[CONF_HOST] == "192.168.1.100"
    assert (
        registry.async_get_device_by_identifier(
            (DOMAIN, DEVICE_ID), mock_config_entry.entry_id
        ).id
        == original_id
    )
    assert mock_config_entry.unique_id == original_unique_id
    assert hass.states.get(ENTITY_ID).state == "heat"
