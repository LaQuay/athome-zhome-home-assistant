"""Home Assistant integration for the legacy At-Home Zhome Cloud."""

from __future__ import annotations

from typing import Any

PLATFORMS = ("climate", "sensor")


async def async_setup_entry(hass: Any, entry: Any) -> bool:
    """Set up At-Home Zhome from a config entry."""

    from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
    from homeassistant.helpers.aiohttp_client import async_get_clientsession

    from .api import (
        AtHomeAuthenticationError,
        AtHomeCloudClient,
        AtHomeConnectionError,
        AtHomeError,
    )
    from .const import CONF_DEVICE_ID, configured_zone_steps
    from .coordinator import AtHomeDataUpdateCoordinator

    try:
        zone_steps = configured_zone_steps(entry.data)
        client = AtHomeCloudClient(
            async_get_clientsession(hass), zone_temperature_steps=zone_steps
        )
        await client.async_login(entry.data["email"], entry.data["password"])
        devices = await client.async_get_devices()
        device = next(
            (
                candidate
                for candidate in devices
                if candidate.device_id == entry.data[CONF_DEVICE_ID]
            ),
            None,
        )
        if device is None:
            raise ConfigEntryNotReady("The configured At-Home webserver is unavailable")
        zones = await client.async_discover_zones(device.device_id)
    except ValueError as err:
        raise ConfigEntryNotReady("The configured At-Home zones are invalid") from err
    except AtHomeAuthenticationError as err:
        raise ConfigEntryAuthFailed from err
    except AtHomeConnectionError as err:
        raise ConfigEntryNotReady from err
    except AtHomeError as err:
        raise ConfigEntryNotReady(str(err)) from err

    coordinator = AtHomeDataUpdateCoordinator(hass, entry, client, device, zones)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: Any, entry: Any) -> bool:
    """Unload an At-Home Zhome config entry."""

    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
