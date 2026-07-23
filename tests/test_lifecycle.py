"""Config-entry lifecycle tests with a simulated Home Assistant shell."""

from __future__ import annotations

import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

import custom_components.athome_zhome as integration
from custom_components.athome_zhome import api
from custom_components.athome_zhome.api import AtHomeDevice, AtHomeZone
from custom_components.athome_zhome.const import (
    AirMode,
    CONF_HALF_STEP_ZONE,
    CONF_WHOLE_STEP_ZONE_1,
    CONF_WHOLE_STEP_ZONE_2,
    CONF_WHOLE_STEP_ZONE_3,
)

ZONE_NAMES = {
    CONF_HALF_STEP_ZONE: "Half-step zone",
    CONF_WHOLE_STEP_ZONE_1: "Whole-step zone one",
    CONF_WHOLE_STEP_ZONE_2: "Whole-step zone two",
    CONF_WHOLE_STEP_ZONE_3: "Whole-step zone three",
}


class _ConfigEntryAuthFailed(Exception):
    pass


class _ConfigEntryNotReady(Exception):
    pass


class _FakeClient:
    instances: list["_FakeClient"] = []

    def __init__(self, session, *, zone_temperature_steps) -> None:
        self.session = session
        self.zone_temperature_steps = zone_temperature_steps
        self.calls: list[str] = []
        self.__class__.instances.append(self)

    async def async_login(self, email, password) -> None:
        self.calls.append("login")

    async def async_get_devices(self):
        self.calls.append("devices")
        return (AtHomeDevice("device-1", "Test home"),)

    async def async_discover_zones(self, device_id):
        self.calls.append("zones")
        return tuple(
            AtHomeZone(
                zone_id=index,
                name=name,
                temperature_step=step,
                min_temperature=15,
                max_temperature=30,
                available_modes=(AirMode.COOL, AirMode.HEAT),
            )
            for index, (name, step) in enumerate(
                (
                    ("Half-step zone", 0.5),
                    ("Whole-step zone one", 1.0),
                    ("Whole-step zone two", 1.0),
                    ("Whole-step zone three", 1.0),
                ),
                start=1,
            )
        )


class _FakeCoordinator:
    instances: list["_FakeCoordinator"] = []

    def __init__(self, hass, entry, client, device, zones) -> None:
        self.hass = hass
        self.entry = entry
        self.client = client
        self.device = device
        self.zones = zones
        self.first_refreshes = 0
        self.__class__.instances.append(self)

    async def async_config_entry_first_refresh(self) -> None:
        self.first_refreshes += 1


class _FakeConfigEntries:
    def __init__(self) -> None:
        self.forwarded: list[tuple] = []
        self.unloaded: list[tuple] = []

    async def async_forward_entry_setups(self, entry, platforms) -> None:
        self.forwarded.append((entry, tuple(platforms)))

    async def async_unload_platforms(self, entry, platforms) -> bool:
        self.unloaded.append((entry, tuple(platforms)))
        return True


def _module(name: str, **attributes) -> ModuleType:
    module = ModuleType(name)
    for key, value in attributes.items():
        setattr(module, key, value)
    return module


class LifecycleTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        _FakeClient.instances.clear()
        _FakeCoordinator.instances.clear()
        coordinator_module = _module(
            "custom_components.athome_zhome.coordinator",
            AtHomeDataUpdateCoordinator=_FakeCoordinator,
        )
        self.modules = patch.dict(
            sys.modules,
            {
                "homeassistant": _module("homeassistant"),
                "homeassistant.exceptions": _module(
                    "homeassistant.exceptions",
                    ConfigEntryAuthFailed=_ConfigEntryAuthFailed,
                    ConfigEntryNotReady=_ConfigEntryNotReady,
                ),
                "homeassistant.helpers": _module("homeassistant.helpers"),
                "homeassistant.helpers.aiohttp_client": _module(
                    "homeassistant.helpers.aiohttp_client",
                    async_get_clientsession=lambda hass: "shared-session",
                ),
                "custom_components.athome_zhome.coordinator": coordinator_module,
            },
        )
        self.modules.start()
        self.client_patch = patch.object(api, "AtHomeCloudClient", _FakeClient)
        self.client_patch.start()

    def tearDown(self) -> None:
        self.client_patch.stop()
        self.modules.stop()

    async def test_load_unload_and_reload(self):
        config_entries = _FakeConfigEntries()
        hass = SimpleNamespace(config_entries=config_entries)
        entry = SimpleNamespace(
            data={
                "email": "owner@example.invalid",
                "password": "password",
                "device_id": "device-1",
                **ZONE_NAMES,
            },
            runtime_data=None,
        )

        self.assertTrue(await integration.async_setup_entry(hass, entry))
        self.assertIs(entry.runtime_data, _FakeCoordinator.instances[0])
        self.assertEqual(_FakeClient.instances[0].calls, ["login", "devices", "zones"])
        self.assertEqual(_FakeCoordinator.instances[0].first_refreshes, 1)
        self.assertEqual(config_entries.forwarded[-1][1], ("climate", "sensor"))

        self.assertTrue(await integration.async_unload_entry(hass, entry))
        self.assertEqual(config_entries.unloaded[-1][1], ("climate", "sensor"))

        self.assertTrue(await integration.async_setup_entry(hass, entry))
        self.assertEqual(len(_FakeClient.instances), 2)
        self.assertEqual(len(_FakeCoordinator.instances), 2)

    async def test_authentication_failure_requests_reauthentication(self):
        class RejectingClient(_FakeClient):
            async def async_login(self, email, password) -> None:
                raise api.AtHomeAuthenticationError

        hass = SimpleNamespace(config_entries=_FakeConfigEntries())
        entry = SimpleNamespace(
            data={
                "email": "owner@example.invalid",
                "password": "wrong",
                "device_id": "device-1",
                **ZONE_NAMES,
            }
        )

        with patch.object(api, "AtHomeCloudClient", RejectingClient):
            with self.assertRaises(_ConfigEntryAuthFailed):
                await integration.async_setup_entry(hass, entry)


if __name__ == "__main__":
    unittest.main()
