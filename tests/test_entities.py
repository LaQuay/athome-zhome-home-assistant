"""Entity tests that do not require a Home Assistant installation."""

from __future__ import annotations

from dataclasses import replace
from enum import IntFlag, StrEnum
import importlib
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

from custom_components.athome_zhome.api import (
    AirMode,
    AtHomeDevice,
    AtHomeZone,
    AtHomeZoneState,
)


class _ClimateEntityFeature(IntFlag):
    TARGET_TEMPERATURE = 1
    TURN_ON = 2
    TURN_OFF = 4


class _HVACMode(StrEnum):
    OFF = "off"
    COOL = "cool"
    HEAT = "heat"
    FAN_ONLY = "fan_only"
    DRY = "dry"


class _UnitOfTemperature(StrEnum):
    CELSIUS = "°C"


class _SensorDeviceClass(StrEnum):
    TEMPERATURE = "temperature"


class _SensorStateClass(StrEnum):
    MEASUREMENT = "measurement"


class _CoordinatorEntity:
    def __init__(self, coordinator, context=None) -> None:
        self.coordinator = coordinator

    @classmethod
    def __class_getitem__(cls, item):
        return cls

    @property
    def available(self) -> bool:
        return self.coordinator.last_update_success


class _DataUpdateCoordinator:
    @classmethod
    def __class_getitem__(cls, item):
        return cls


class _DeviceInfo(dict):
    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)


class _HomeAssistantError(Exception):
    pass


def _module(name: str, **attributes) -> ModuleType:
    module = ModuleType(name)
    for key, value in attributes.items():
        setattr(module, key, value)
    return module


def _home_assistant_stubs() -> dict[str, ModuleType]:
    return {
        "homeassistant": _module("homeassistant"),
        "homeassistant.components": _module("homeassistant.components"),
        "homeassistant.components.climate": _module(
            "homeassistant.components.climate",
            ClimateEntity=type("ClimateEntity", (), {}),
            ClimateEntityFeature=_ClimateEntityFeature,
            HVACMode=_HVACMode,
        ),
        "homeassistant.components.sensor": _module(
            "homeassistant.components.sensor",
            SensorDeviceClass=_SensorDeviceClass,
            SensorEntity=type("SensorEntity", (), {}),
            SensorStateClass=_SensorStateClass,
        ),
        "homeassistant.config_entries": _module(
            "homeassistant.config_entries", ConfigEntry=type("ConfigEntry", (), {})
        ),
        "homeassistant.const": _module(
            "homeassistant.const",
            ATTR_TEMPERATURE="temperature",
            UnitOfTemperature=_UnitOfTemperature,
        ),
        "homeassistant.core": _module(
            "homeassistant.core", HomeAssistant=type("HomeAssistant", (), {})
        ),
        "homeassistant.exceptions": _module(
            "homeassistant.exceptions",
            ConfigEntryAuthFailed=type("ConfigEntryAuthFailed", (Exception,), {}),
            HomeAssistantError=_HomeAssistantError,
        ),
        "homeassistant.helpers": _module("homeassistant.helpers"),
        "homeassistant.helpers.device_registry": _module(
            "homeassistant.helpers.device_registry", DeviceInfo=_DeviceInfo
        ),
        "homeassistant.helpers.update_coordinator": _module(
            "homeassistant.helpers.update_coordinator",
            CoordinatorEntity=_CoordinatorEntity,
            DataUpdateCoordinator=_DataUpdateCoordinator,
            UpdateFailed=type("UpdateFailed", (Exception,), {}),
        ),
    }


class _FakeClient:
    def __init__(self) -> None:
        self.operations: list[tuple] = []

    async def async_set_temperature(self, zone, state, temperature) -> None:
        self.operations.append(("temperature", zone.zone_id, temperature))

    async def async_set_mode(self, zone, state, mode) -> None:
        self.operations.append(("mode", zone.zone_id, mode))

    async def async_set_power(self, zone, on) -> None:
        self.operations.append(("power", zone.zone_id, on))


class _FakeCoordinator:
    def __init__(self, zones, states) -> None:
        self.client = _FakeClient()
        self.device = AtHomeDevice("device-1", "Test home")
        self.zones = {zone.zone_id: zone for zone in zones}
        self.data = {state.zone_id: state for state in states}
        self.last_update_success = True
        self.refreshed: list[int] = []

    async def async_refresh_zone(self, zone_id: int) -> None:
        self.refreshed.append(zone_id)


def _zones_and_states():
    names_and_steps = (
        ("Half-step zone", 0.5),
        ("Whole-step zone one", 1.0),
        ("Whole-step zone two", 1.0),
        ("Whole-step zone three", 1.0),
    )
    zones = tuple(
        AtHomeZone(
            zone_id=index,
            name=name,
            temperature_step=step,
            min_temperature=15,
            max_temperature=30,
            available_modes=(
                AirMode.STOP,
                AirMode.COOL,
                AirMode.HEAT,
                AirMode.FAN,
                AirMode.DRY,
            ),
        )
        for index, (name, step) in enumerate(names_and_steps, start=1)
    )
    states = tuple(
        AtHomeZoneState(
            zone_id=zone.zone_id,
            on=True,
            room_temperature=20.0 + zone.zone_id,
            target_temperature=22.5 if zone.zone_id == 1 else 22.0,
            min_temperature=15,
            max_temperature=30,
            mode=AirMode.COOL,
            available_modes=zone.available_modes,
            master=zone.zone_id == 1,
        )
        for zone in zones
    )
    return zones, states


class EntityTest(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._patcher = patch.dict(sys.modules, _home_assistant_stubs())
        cls._patcher.start()
        for module_name in (
            "custom_components.athome_zhome.coordinator",
            "custom_components.athome_zhome.entity",
            "custom_components.athome_zhome.climate",
            "custom_components.athome_zhome.sensor",
        ):
            sys.modules.pop(module_name, None)
        cls.climate = importlib.import_module(
            "custom_components.athome_zhome.climate"
        )
        cls.sensor = importlib.import_module("custom_components.athome_zhome.sensor")

    @classmethod
    def tearDownClass(cls) -> None:
        for module_name in (
            "custom_components.athome_zhome.coordinator",
            "custom_components.athome_zhome.entity",
            "custom_components.athome_zhome.climate",
            "custom_components.athome_zhome.sensor",
        ):
            sys.modules.pop(module_name, None)
        cls._patcher.stop()

    async def test_exactly_four_climates_and_four_shared_state_sensors(self):
        zones, states = _zones_and_states()
        coordinator = _FakeCoordinator(zones, states)
        entry = SimpleNamespace(runtime_data=coordinator)
        climates = []
        sensors = []

        await self.climate.async_setup_entry(
            None, entry, lambda entities: climates.extend(entities)
        )
        await self.sensor.async_setup_entry(
            None, entry, lambda entities: sensors.extend(entities)
        )

        self.assertEqual(len(climates), 4)
        self.assertEqual(len(sensors), 4)
        self.assertEqual(
            [entity._attr_name for entity in climates], [z.name for z in zones]
        )
        self.assertEqual(
            [entity._attr_name for entity in sensors],
            [f"Temperature {zone.name}" for zone in zones],
        )
        self.assertEqual(
            [entity.current_temperature for entity in climates], [21, 22, 23, 24]
        )
        self.assertEqual([entity.native_value for entity in sensors], [21, 22, 23, 24])
        self.assertEqual(coordinator.client.operations, [])

        for climate_entity, sensor_entity in zip(climates, sensors, strict=True):
            self.assertEqual(
                climate_entity._attr_device_info, sensor_entity._attr_device_info
            )

        coordinator.data[1] = replace(states[0], room_temperature=24.2)
        self.assertEqual(climates[0].current_temperature, 24.2)
        self.assertEqual(sensors[0].native_value, 24.2)
        self.assertEqual(coordinator.client.operations, [])

    async def test_steps_history_metadata_and_narrow_writes(self):
        zones, states = _zones_and_states()
        coordinator = _FakeCoordinator(zones, states)
        half_step_climate = self.climate.AtHomeClimate(coordinator, zones[0])
        sensor = self.sensor.AtHomeRoomTemperatureSensor(coordinator, zones[0])

        self.assertEqual(half_step_climate._attr_target_temperature_step, 0.5)
        self.assertEqual(sensor._attr_device_class, _SensorDeviceClass.TEMPERATURE)
        self.assertEqual(sensor._attr_state_class, _SensorStateClass.MEASUREMENT)
        self.assertEqual(
            sensor._attr_native_unit_of_measurement, _UnitOfTemperature.CELSIUS
        )

        await half_step_climate.async_set_temperature(temperature=23.5)
        self.assertEqual(coordinator.client.operations, [("temperature", 1, 23.5)])
        self.assertEqual(coordinator.refreshed, [1])

        coordinator.client.operations.clear()
        coordinator.refreshed.clear()
        await half_step_climate.async_set_temperature(
            temperature=states[0].target_temperature
        )
        self.assertEqual(coordinator.client.operations, [])
        self.assertEqual(coordinator.refreshed, [])

    async def test_mode_change_never_redirects_through_another_zone(self):
        zones, states = _zones_and_states()
        states = (replace(states[0], on=False), *states[1:])
        coordinator = _FakeCoordinator(zones, states)
        half_step_climate = self.climate.AtHomeClimate(coordinator, zones[0])

        await half_step_climate.async_set_hvac_mode(_HVACMode.HEAT)

        self.assertEqual(
            coordinator.client.operations,
            [("mode", 1, AirMode.HEAT), ("power", 1, True)],
        )
        self.assertEqual(coordinator.refreshed, [1])

        slave = self.climate.AtHomeClimate(coordinator, zones[1])
        with self.assertRaises(_HomeAssistantError):
            await slave.async_set_hvac_mode(_HVACMode.HEAT)
        self.assertFalse(
            any(operation[1] != 1 for operation in coordinator.client.operations)
        )


if __name__ == "__main__":
    unittest.main()
