"""Websocket API for AccCloud cards."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import AuthenticationError, UnexpectedResponse
from .const import DATA_CLIENT, DATA_EVENT_STREAM, DOMAIN
from .stream import AccCloudEventStream


def async_setup_websocket(hass: HomeAssistant) -> None:
    """Register AccCloud websocket commands."""
    websocket_api.async_register_command(hass, websocket_get_entries)
    websocket_api.async_register_command(hass, websocket_subscribe_updates)
    websocket_api.async_register_command(hass, websocket_get_devices)
    websocket_api.async_register_command(hass, websocket_get_device_state)
    websocket_api.async_register_command(hass, websocket_get_device_activity)
    websocket_api.async_register_command(hass, websocket_get_device_room_temp_chart)
    websocket_api.async_register_command(hass, websocket_set_device_state)
    websocket_api.async_register_command(hass, websocket_get_locations)
    websocket_api.async_register_command(hass, websocket_get_location_activity)
    websocket_api.async_register_command(hass, websocket_set_location_state)
    websocket_api.async_register_command(
        hass, websocket_set_location_resident_password
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): "accloud/get_entries",
    }
)
@websocket_api.async_response
async def websocket_get_entries(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict,
) -> None:
    """Return loaded AccCloud config entries for card auto-configuration."""
    entries = [
        {"entry_id": entry.entry_id, "title": entry.title}
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.entry_id in hass.data.get(DOMAIN, {})
    ]
    connection.send_result(msg["id"], {"entries": entries})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "accloud/subscribe_updates",
        vol.Required("entry_id"): str,
    }
)
@callback
def websocket_subscribe_updates(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Subscribe one card connection to backend invalidations."""
    entry_data = hass.data.get(DOMAIN, {}).get(msg["entry_id"])
    stream = (
        entry_data.get(DATA_EVENT_STREAM)
        if isinstance(entry_data, dict)
        else None
    )
    if not isinstance(stream, AccCloudEventStream) or stream.stopping:
        connection.send_error(
            msg["id"], "not_found", "Unknown AccCloud config entry"
        )
        return

    @callback
    def forward_event(event: dict[str, Any]) -> None:
        connection.send_event(msg["id"], event)

    connection.subscriptions[msg["id"]] = stream.async_subscribe_updates(
        forward_event
    )
    connection.send_result(msg["id"])
    connection.send_event(
        msg["id"],
        {
            "type": "stream_status",
            "entry_id": msg["entry_id"],
            "connected": stream.connected,
            "scopes": [],
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): "accloud/get_devices",
        vol.Required("entry_id"): str,
        vol.Optional("page", default=0): vol.Coerce(int),
        vol.Optional("page_size", default=25): vol.Coerce(int),
        vol.Optional("search", default=""): str,
        vol.Optional("sort_key", default="location"): str,
        vol.Optional("sort_dir", default=1): vol.In([1, -1]),
        vol.Optional("filters", default={}): dict,
    }
)
@websocket_api.async_response
async def websocket_get_devices(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return one page of AccCloud devices."""
    await _send_table(hass, connection, msg, "devices", "devices")


@websocket_api.websocket_command(
    {
        vol.Required("type"): "accloud/get_locations",
        vol.Required("entry_id"): str,
        vol.Optional("page", default=0): vol.Coerce(int),
        vol.Optional("page_size", default=25): vol.Coerce(int),
        vol.Optional("search", default=""): str,
        vol.Optional("sort_key", default="number"): str,
        vol.Optional("sort_dir", default=1): vol.In([1, -1]),
        vol.Optional("filters", default={}): dict,
    }
)
@websocket_api.async_response
async def websocket_get_locations(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return one page of AccCloud locations."""
    await _send_table(hass, connection, msg, "locations", "locations")


@websocket_api.websocket_command(
    {
        vol.Required("type"): "accloud/get_device_state",
        vol.Required("entry_id"): str,
        vol.Required("device_id"): str,
    }
)
@websocket_api.async_response
async def websocket_get_device_state(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return the current control state for one AccCloud device."""
    client = _client_for_entry(hass, msg["entry_id"])
    if client is None:
        connection.send_error(msg["id"], "not_found", "Unknown AccCloud config entry")
        return
    try:
        result = await client.async_device_state(
            async_get_clientsession(hass),
            msg["device_id"],
        )
    except AuthenticationError:
        connection.send_error(msg["id"], "invalid_auth", "AccCloud token rejected")
        return
    except UnexpectedResponse as err:
        connection.send_error(msg["id"], "request_failed", str(err))
        return
    except Exception as err:
        connection.send_error(msg["id"], "unknown_error", str(err))
        return
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "accloud/get_device_activity",
        vol.Required("entry_id"): str,
        vol.Required("device_id"): str,
        vol.Optional("limit", default=25): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=100)
        ),
    }
)
@websocket_api.async_response
async def websocket_get_device_activity(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return recent activity for one AccCloud device."""
    client = _client_for_entry(hass, msg["entry_id"])
    if client is None:
        connection.send_error(msg["id"], "not_found", "Unknown AccCloud config entry")
        return
    try:
        result = await client.async_device_activity(
            async_get_clientsession(hass),
            msg["device_id"],
            limit=msg["limit"],
        )
    except AuthenticationError:
        connection.send_error(msg["id"], "invalid_auth", "AccCloud token rejected")
        return
    except UnexpectedResponse as err:
        connection.send_error(msg["id"], "request_failed", str(err))
        return
    except Exception as err:
        connection.send_error(msg["id"], "unknown_error", str(err))
        return
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "accloud/get_device_room_temp_chart",
        vol.Required("entry_id"): str,
        vol.Required("device_id"): str,
        vol.Optional("range", default="24h"): vol.In(["24h", "7d", "30d"]),
        vol.Optional("tz_offset_minutes", default=0): vol.All(
            vol.Coerce(int), vol.Range(min=-14 * 60, max=14 * 60)
        ),
    }
)
@websocket_api.async_response
async def websocket_get_device_room_temp_chart(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return room temperature chart data for one AccCloud device."""
    client = _client_for_entry(hass, msg["entry_id"])
    if client is None:
        connection.send_error(msg["id"], "not_found", "Unknown AccCloud config entry")
        return
    try:
        result = await client.async_device_room_temp_chart(
            async_get_clientsession(hass),
            msg["device_id"],
            range_key=msg["range"],
            timezone_offset_minutes=msg["tz_offset_minutes"],
        )
    except AuthenticationError:
        connection.send_error(msg["id"], "invalid_auth", "AccCloud token rejected")
        return
    except UnexpectedResponse as err:
        connection.send_error(msg["id"], "request_failed", str(err))
        return
    except Exception as err:
        connection.send_error(msg["id"], "unknown_error", str(err))
        return
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "accloud/set_device_state",
        vol.Required("entry_id"): str,
        vol.Required("device_id"): str,
        vol.Required("state"): dict,
    }
)
@websocket_api.async_response
async def websocket_set_device_state(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Apply a draft control state to one AccCloud device."""
    client = _client_for_entry(hass, msg["entry_id"])
    if client is None:
        connection.send_error(msg["id"], "not_found", "Unknown AccCloud config entry")
        return
    try:
        result = await client.async_set_device_state(
            async_get_clientsession(hass),
            msg["device_id"],
            msg["state"],
        )
    except AuthenticationError:
        connection.send_error(msg["id"], "invalid_auth", "AccCloud token rejected")
        return
    except UnexpectedResponse as err:
        code = str(err.payload.get("code") or "request_failed")
        connection.send_error(msg["id"], code, str(err))
        return
    except Exception as err:
        connection.send_error(msg["id"], "unknown_error", str(err))
        return
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "accloud/get_location_activity",
        vol.Required("entry_id"): str,
        vol.Required("location_id"): str,
        vol.Optional("limit", default=25): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=100)
        ),
    }
)
@websocket_api.async_response
async def websocket_get_location_activity(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return recent activity for one AccCloud location."""
    client = _client_for_entry(hass, msg["entry_id"])
    if client is None:
        connection.send_error(msg["id"], "not_found", "Unknown AccCloud config entry")
        return
    try:
        result = await client.async_location_activity(
            async_get_clientsession(hass),
            msg["location_id"],
            limit=msg["limit"],
        )
    except AuthenticationError:
        connection.send_error(msg["id"], "invalid_auth", "AccCloud token rejected")
        return
    except UnexpectedResponse as err:
        connection.send_error(msg["id"], "request_failed", str(err))
        return
    except Exception as err:
        connection.send_error(msg["id"], "unknown_error", str(err))
        return
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "accloud/set_location_state",
        vol.Required("entry_id"): str,
        vol.Required("location_id"): str,
        vol.Required("state"): dict,
    }
)
@websocket_api.async_response
async def websocket_set_location_state(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Apply a draft control state to every online device in one location."""
    client = _client_for_entry(hass, msg["entry_id"])
    if client is None:
        connection.send_error(msg["id"], "not_found", "Unknown AccCloud config entry")
        return
    try:
        result = await client.async_set_location_state(
            async_get_clientsession(hass),
            msg["location_id"],
            msg["state"],
        )
    except AuthenticationError:
        connection.send_error(msg["id"], "invalid_auth", "AccCloud token rejected")
        return
    except UnexpectedResponse as err:
        connection.send_error(msg["id"], "request_failed", str(err))
        return
    except Exception as err:
        connection.send_error(msg["id"], "unknown_error", str(err))
        return
    connection.send_result(msg["id"], result)


@websocket_api.require_admin
@websocket_api.async_response
@websocket_api.websocket_command(
    {
        vol.Required("type"): "accloud/set_location_resident_password",
        vol.Required("entry_id"): str,
        vol.Required("location_id"): str,
        vol.Required("password"): vol.All(str, vol.Length(min=8)),
    }
)
async def websocket_set_location_resident_password(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Change the resident login password for one AccCloud location."""
    client = _client_for_entry(hass, msg["entry_id"])
    if client is None:
        connection.send_error(msg["id"], "not_found", "Unknown AccCloud config entry")
        return
    try:
        result = await client.async_set_location_resident_password(
            async_get_clientsession(hass),
            msg["location_id"],
            msg["password"],
        )
    except AuthenticationError:
        connection.send_error(msg["id"], "invalid_auth", "AccCloud token rejected")
        return
    except UnexpectedResponse as err:
        connection.send_error(msg["id"], "request_failed", str(err))
        return
    except Exception as err:
        connection.send_error(msg["id"], "unknown_error", str(err))
        return
    connection.send_result(msg["id"], result)


async def _send_table(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
    table: str,
    response_key: str,
) -> None:
    """Fetch and send one table response."""
    client = _client_for_entry(hass, msg["entry_id"])
    if client is None:
        connection.send_error(msg["id"], "not_found", "Unknown AccCloud config entry")
        return
    try:
        result = await client.async_table(
            async_get_clientsession(hass),
            table,
            page=msg["page"],
            page_size=msg["page_size"],
            search=msg["search"],
            sort_key=msg["sort_key"],
            sort_dir=msg["sort_dir"],
            filters=msg["filters"],
        )
    except AuthenticationError:
        connection.send_error(msg["id"], "invalid_auth", "AccCloud token rejected")
        return
    except UnexpectedResponse as err:
        connection.send_error(msg["id"], "request_failed", str(err))
        return
    except Exception as err:
        connection.send_error(msg["id"], "unknown_error", str(err))
        return
    connection.send_result(
        msg["id"],
        {
            "entry_id": msg["entry_id"],
            response_key: result["rows"],
            **{key: value for key, value in result.items() if key != "rows"},
        },
    )


def _client_for_entry(hass: HomeAssistant, entry_id: str):
    """Return the AccCloud client for a loaded config entry."""
    entry_data = hass.data.get(DOMAIN, {}).get(entry_id)
    if isinstance(entry_data, dict):
        return entry_data.get(DATA_CLIENT)
    return entry_data
