"""Password format and normalization through the supported authentication flows."""

from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components.zentraly.const import DOMAIN
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.const import (
    CONF_DEVICE_ID,
    CONF_HOST,
    CONF_MAC,
    CONF_PASSWORD,
    CONF_PORT,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .conftest import DEVICE_ID, HOST, MAC, PASSWORD, PORT
from .test_config_flow import _zeroconf_info
from .test_manual_setup import _start_manual_flow

pytestmark = pytest.mark.usefixtures("mock_setup_entry", "mock_api")
type PasswordFlow = tuple[ConfigFlowResult, dict[str, Any], FlowResultType]


@pytest.fixture(params=["manual", "discovery", "reauth"])
async def password_flow(
    hass: HomeAssistant, request: pytest.FixtureRequest
) -> PasswordFlow:
    """Start authentication through each public configuration entry point."""
    payload: dict[str, Any] = {CONF_PASSWORD: "aBc123"}
    if request.param == "manual":
        result = await _start_manual_flow(hass)
        payload.update({CONF_HOST: HOST, CONF_DEVICE_ID: DEVICE_ID})
    elif request.param == "discovery":
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_ZEROCONF},
            data=_zeroconf_info(),
        )
    else:
        entry = MockConfigEntry(
            domain=DOMAIN,
            unique_id=DEVICE_ID,
            data={
                CONF_HOST: HOST,
                CONF_PORT: PORT,
                CONF_DEVICE_ID: DEVICE_ID,
                CONF_MAC: MAC,
                CONF_PASSWORD: PASSWORD,
            },
        )
        entry.add_to_hass(hass)
        result = await entry.start_reauth_flow(hass)
        return result, payload, FlowResultType.ABORT
    return result, payload, FlowResultType.CREATE_ENTRY


async def test_password_normalization(
    hass: HomeAssistant, password_flow: PasswordFlow, mock_api_class: MagicMock
) -> None:
    """Send and persist the same uppercase password through all auth paths."""
    result, payload, expected = password_flow
    with patch.object(hass.config_entries, "async_reload", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], payload
        )
        await hass.async_block_till_done()
    assert result["type"] is expected
    assert mock_api_class.call_args.kwargs[CONF_PASSWORD] == "ABC123"
    assert hass.config_entries.async_entries(DOMAIN)[0].data[CONF_PASSWORD] == "ABC123"


async def test_invalid_password_recovery(
    hass: HomeAssistant, password_flow: PasswordFlow, mock_api_class: MagicMock
) -> None:
    """Malformed credentials never create a client and remain correctable."""
    result, payload, expected = password_flow
    with patch.object(hass.config_entries, "async_reload", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {**payload, CONF_PASSWORD: "AB!123"}
        )
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {CONF_PASSWORD: "invalid_password_format"}
        mock_api_class.assert_not_called()
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], payload
        )
        await hass.async_block_till_done()
    assert result["type"] is expected
    assert hass.config_entries.async_entries(DOMAIN)[0].data[CONF_PASSWORD] == "ABC123"


@pytest.mark.parametrize("password", ["", "ABC12", "ABC1234", "AB 123", "ÁBC123"])
async def test_password_format_boundaries(
    hass: HomeAssistant, mock_api_class: MagicMock, password: str
) -> None:
    """Reject lengths, spaces and non-ASCII characters before authentication."""
    result = await _start_manual_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: HOST, CONF_DEVICE_ID: DEVICE_ID, CONF_PASSWORD: password},
    )
    assert result["errors"] == {CONF_PASSWORD: "invalid_password_format"}
    mock_api_class.assert_not_called()
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: HOST, CONF_DEVICE_ID: DEVICE_ID, CONF_PASSWORD: PASSWORD},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
