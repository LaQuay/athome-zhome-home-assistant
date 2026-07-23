"""Climate entities for the four authorized At-Home zones."""

from __future__ import annotations

import math
from typing import Any

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.exceptions import HomeAssistantError

from .api import AirMode, AtHomeError, AtHomeOperationError
from .coordinator import AtHomeDataUpdateCoordinator
from .entity import AtHomeZoneEntity

MODE_TO_HA = {
    AirMode.COOL: HVACMode.COOL,
    AirMode.HEAT: HVACMode.HEAT,
    AirMode.FAN: HVACMode.FAN_ONLY,
    AirMode.DRY: HVACMode.DRY,
}
HA_TO_MODE = {value: key for key, value in MODE_TO_HA.items()}


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    """Set up exactly one climate entity per authorized zone."""

    coordinator: AtHomeDataUpdateCoordinator = entry.runtime_data
    async_add_entities(
        AtHomeClimate(coordinator, zone) for zone in coordinator.zones.values()
    )


class AtHomeClimate(AtHomeZoneEntity, ClimateEntity):
    """A deliberately small At-Home climate control."""

    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )
    _attr_temperature_unit = UnitOfTemperature.CELSIUS

    def __init__(self, coordinator, zone) -> None:
        super().__init__(coordinator, zone)
        self._attr_name = zone.name
        self._attr_unique_id = (
            f"{coordinator.device.device_id}_{zone.zone_id}_climate"
        )
        self._attr_target_temperature_step = zone.temperature_step

    @property
    def current_temperature(self) -> float | None:
        state = self.zone_state
        return state.room_temperature if state else None

    @property
    def target_temperature(self) -> float | None:
        state = self.zone_state
        return state.target_temperature if state else None

    @property
    def min_temp(self) -> float:
        state = self.zone_state
        return state.min_temperature if state else self.zone.min_temperature

    @property
    def max_temp(self) -> float:
        state = self.zone_state
        return state.max_temperature if state else self.zone.max_temperature

    @property
    def hvac_mode(self) -> HVACMode:
        state = self.zone_state
        if state is None or not state.on:
            return HVACMode.OFF
        return MODE_TO_HA.get(state.mode, HVACMode.OFF)

    @property
    def hvac_modes(self) -> list[HVACMode]:
        state = self.zone_state
        if state is None:
            return [HVACMode.OFF]
        active = [
            MODE_TO_HA[mode]
            for mode in state.available_modes
            if mode in MODE_TO_HA
        ]
        if state.master:
            return list(dict.fromkeys([HVACMode.OFF, *active]))
        current = MODE_TO_HA.get(state.mode)
        return [HVACMode.OFF, current] if current is not None else [HVACMode.OFF]

    async def async_set_temperature(self, **kwargs: Any) -> None:
        value = kwargs.get(ATTR_TEMPERATURE)
        state = self.zone_state
        if value is None or state is None:
            raise HomeAssistantError("No current At-Home zone state is available")
        if state.target_temperature is not None and math.isclose(
            float(value), state.target_temperature, abs_tol=1e-7
        ):
            return
        await self._async_write(
            self.coordinator.client.async_set_temperature(
                self.zone, state, float(value)
            )
        )

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        state = self.zone_state
        if state is None:
            raise HomeAssistantError("No current At-Home zone state is available")
        if hvac_mode is HVACMode.OFF:
            await self.async_turn_off()
            return
        mode = HA_TO_MODE.get(hvac_mode)
        if mode is None:
            raise HomeAssistantError("The requested At-Home HVAC mode is unsupported")
        if not state.master:
            if state.mode != mode:
                raise HomeAssistantError(
                    "Only an authorized master zone can change mode"
                )
            if not state.on:
                await self.async_turn_on()
            return
        changed = False
        if state.mode != mode:
            await self._async_write(
                self.coordinator.client.async_set_mode(self.zone, state, mode),
                refresh=False,
            )
            changed = True
        if not state.on:
            await self._async_write(
                self.coordinator.client.async_set_power(self.zone, True),
                refresh=False,
            )
            changed = True
        if changed:
            await self.coordinator.async_refresh_zone(self.zone.zone_id)

    async def async_turn_on(self) -> None:
        state = self.zone_state
        if state is not None and state.on:
            return
        await self._async_write(
            self.coordinator.client.async_set_power(self.zone, True)
        )

    async def async_turn_off(self) -> None:
        state = self.zone_state
        if state is not None and not state.on:
            return
        await self._async_write(
            self.coordinator.client.async_set_power(self.zone, False)
        )

    async def _async_write(self, operation, *, refresh: bool = True) -> None:
        try:
            await operation
            if refresh:
                await self.coordinator.async_refresh_zone(self.zone.zone_id)
        except AtHomeOperationError as err:
            raise HomeAssistantError(str(err)) from err
        except AtHomeError as err:
            raise HomeAssistantError(
                "At-Home could not complete the HVAC request"
            ) from err
