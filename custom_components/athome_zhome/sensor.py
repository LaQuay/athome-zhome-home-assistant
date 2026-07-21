"""Temperature sensors for At-Home Zhome."""

from __future__ import annotations

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import UnitOfTemperature

from .coordinator import AtHomeDataUpdateCoordinator
from .entity import AtHomeZoneEntity


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    """Set up one room-temperature sensor per authorized zone."""

    coordinator: AtHomeDataUpdateCoordinator = entry.runtime_data
    async_add_entities(
        AtHomeRoomTemperatureSensor(coordinator, zone)
        for zone in coordinator.zones.values()
    )


class AtHomeRoomTemperatureSensor(AtHomeZoneEntity, SensorEntity):
    """A measurement sensor that shares the climate coordinator response."""

    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator, zone) -> None:
        super().__init__(coordinator, zone)
        self._attr_name = f"Temperature {zone.name}"
        self._attr_unique_id = (
            f"{coordinator.device.device_id}_{zone.zone_id}_room_temperature"
        )

    @property
    def native_value(self) -> float | None:
        state = self.zone_state
        return state.room_temperature if state else None
