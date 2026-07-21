"""Data coordinator for At-Home Zhome."""

from __future__ import annotations

import asyncio
from datetime import timedelta
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    AtHomeAuthenticationError,
    AtHomeCloudClient,
    AtHomeDevice,
    AtHomeError,
    AtHomeZone,
    AtHomeZoneState,
)
from .const import DOMAIN, POLL_INTERVAL_SECONDS

_LOGGER = logging.getLogger(__name__)


class AtHomeDataUpdateCoordinator(
    DataUpdateCoordinator[dict[int, AtHomeZoneState]]
):
    """Fetch the four authorized zones sequentially."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: AtHomeCloudClient,
        device: AtHomeDevice,
        zones: tuple[AtHomeZone, ...],
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=POLL_INTERVAL_SECONDS),
        )
        self.client = client
        self.device = device
        self.zones = {zone.zone_id: zone for zone in zones}
        self._zone_data_lock = asyncio.Lock()
        self._warned_no_master = False

    async def _async_update_data(self) -> dict[int, AtHomeZoneState]:
        try:
            async with self._zone_data_lock:
                states: dict[int, AtHomeZoneState] = {}
                for zone in self.zones.values():
                    states[zone.zone_id] = await self.client.async_get_zone_state(zone)
            if not self._warned_no_master and not any(
                state.master for state in states.values()
            ):
                _LOGGER.warning(
                    "None of the four authorized At-Home zones can change HVAC mode"
                )
                self._warned_no_master = True
            return states
        except AtHomeAuthenticationError as err:
            raise ConfigEntryAuthFailed from err
        except AtHomeError as err:
            raise UpdateFailed(str(err)) from err

    async def async_refresh_zone(self, zone_id: int) -> None:
        """Refresh only one authorized zone after a write."""

        zone = self.zones.get(zone_id)
        if zone is None:
            raise UpdateFailed("A non-authorized zone refresh was rejected")
        async with self._zone_data_lock:
            try:
                state = await self.client.async_get_zone_state(zone)
            except AtHomeAuthenticationError as err:
                raise ConfigEntryAuthFailed from err
            except AtHomeError as err:
                raise UpdateFailed(str(err)) from err
            data = dict(self.data or {})
            data[zone_id] = state
            self.async_set_updated_data(data)
