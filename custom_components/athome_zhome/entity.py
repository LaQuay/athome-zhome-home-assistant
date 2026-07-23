"""Base entities for At-Home Zhome."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import AtHomeZone, AtHomeZoneState
from .const import DOMAIN
from .coordinator import AtHomeDataUpdateCoordinator


class AtHomeZoneEntity(CoordinatorEntity[AtHomeDataUpdateCoordinator]):
    """Base class shared by climate and temperature sensor entities."""

    _attr_has_entity_name = False

    def __init__(
        self, coordinator: AtHomeDataUpdateCoordinator, zone: AtHomeZone
    ) -> None:
        super().__init__(coordinator)
        self.zone = zone
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{coordinator.device.device_id}:{zone.zone_id}")},
            name=zone.name,
            manufacturer="Corporación Empresarial Altra",
            model="Zhome / At-Home Cloud",
        )

    @property
    def zone_state(self) -> AtHomeZoneState | None:
        """Return the shared state fetched once for both entity platforms."""

        if self.coordinator.data is None:
            return None
        return self.coordinator.data.get(self.zone.zone_id)

    @property
    def available(self) -> bool:
        """Report availability only when this zone has current coordinator data."""

        return super().available and self.zone_state is not None
