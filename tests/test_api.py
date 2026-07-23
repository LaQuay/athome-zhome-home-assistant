"""Tests for the restricted At-Home Cloud client."""

from __future__ import annotations

import asyncio
from copy import deepcopy
import json
from pathlib import Path
import unittest

from custom_components.athome_zhome.api import (
    AirMode,
    AtHomeAuthenticationError,
    AtHomeCloudClient,
    AtHomeContractError,
    AtHomeOperationError,
    AtHomeRateLimitError,
    AtHomeZone,
    AtHomeZoneError,
    AtHomeZoneState,
)

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class FakeResponse:
    def __init__(self, status: int, payload, headers=None) -> None:
        self.status = status
        self.payload = payload
        self.headers = headers or {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback) -> None:
        return None

    async def json(self, content_type=None):
        if isinstance(self.payload, BaseException):
            raise self.payload
        return self.payload


class FakeSession:
    def __init__(self, responses) -> None:
        self.responses = list(responses)
        self.requests: list[dict] = []

    def request(self, method, url, **kwargs):
        self.requests.append({"method": method, "url": url, **kwargs})
        if not self.responses:
            raise AssertionError("Unexpected HTTP request")
        response = self.responses.pop(0)
        return FakeResponse(*response)


class FakeTime:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    async def sleep(self, delay: float) -> None:
        self.sleeps.append(delay)
        self.now += delay


LOGIN = (
    200,
    {
        "user": {
            "id": "user-1",
            "email": "owner@example.invalid",
            "authentication_token": "test-token",
        }
    },
)
DEVICES = (
    200,
    {
        "device_relations": [
            {"device": {"id": "device-1", "name": "Test home"}}
        ]
    },
)
ZONE_STEPS = {
    "Half-step zone": 0.5,
    "Whole-step zone one": 1.0,
    "Whole-step zone two": 1.0,
    "Whole-step zone three": 1.0,
}


class AtHomeClientTest(unittest.IsolatedAsyncioTestCase):
    def make_client(self, responses):
        fake_time = FakeTime()
        session = FakeSession(responses)
        client = AtHomeCloudClient(
            session,
            zone_temperature_steps=ZONE_STEPS,
            min_request_gap=1.1,
            clock=fake_time.clock,
            sleep=fake_time.sleep,
        )
        return client, session, fake_time

    async def prepare(self, extra_responses=()):
        responses = [LOGIN, DEVICES, (200, fixture("system.json")), *extra_responses]
        client, session, fake_time = self.make_client(responses)
        await client.async_login("owner@example.invalid", "password")
        await client.async_get_devices()
        zones = await client.async_discover_zones("device-1")
        return client, session, fake_time, zones

    async def test_discovery_keeps_only_exact_allowlist(self):
        client, session, _, zones = await self.prepare()

        self.assertEqual(
            [zone.name for zone in zones],
            list(ZONE_STEPS),
        )
        self.assertEqual([zone.zone_id for zone in zones], [1, 2, 3, 4])
        self.assertEqual(zones[0].temperature_step, 0.5)
        self.assertEqual([zone.temperature_step for zone in zones[1:]], [1.0] * 3)
        self.assertNotIn(90, client.zones)
        self.assertEqual(len(session.requests), 3)
        system_request = session.requests[-1]
        self.assertEqual(system_request["json"], {})
        self.assertNotIn("data", system_request)
        self.assertTrue(
            system_request["headers"]["Content-Type"].startswith(
                "application/x-www-form-urlencoded"
            )
        )

    async def test_discovery_rejects_missing_duplicate_or_shared_ids(self):
        missing = deepcopy(fixture("system.json"))
        missing["zones"] = [
            zone
            for zone in missing["zones"]
            if zone.get("name") != "Whole-step zone two"
        ]
        duplicate = deepcopy(fixture("system.json"))
        extra_zone = deepcopy(duplicate["zones"][0])
        extra_zone["zoneID"] = 91
        duplicate["zones"].append(extra_zone)
        shared_id = deepcopy(fixture("system.json"))
        shared_id["zones"][1]["zoneID"] = shared_id["zones"][0]["zoneID"]

        for system_payload in (missing, duplicate, shared_id):
            with self.subTest(system_payload=system_payload):
                client, session, _ = self.make_client(
                    [LOGIN, DEVICES, (200, system_payload)]
                )
                await client.async_login("owner@example.invalid", "password")
                await client.async_get_devices()
                with self.assertRaises(AtHomeZoneError):
                    await client.async_discover_zones("device-1")
                self.assertFalse(
                    any(
                        request["url"].endswith("/components")
                        for request in session.requests
                    )
                )

    async def test_malformed_unrelated_zone_is_ignored(self):
        system_payload = deepcopy(fixture("system.json"))
        system_payload["zones"].extend(
            [{}, {"name": 123, "alarm": {"secret": "ignored"}}]
        )
        client, _, _ = self.make_client(
            [LOGIN, DEVICES, (200, system_payload)]
        )
        await client.async_login("owner@example.invalid", "password")
        await client.async_get_devices()

        zones = await client.async_discover_zones("device-1")

        self.assertEqual(len(zones), 4)

    async def test_state_discards_unrelated_fields(self):
        client, _, _, zones = await self.prepare(
            [(200, fixture("component_master.json"))]
        )

        state = await client.async_get_zone_state(zones[0])

        self.assertEqual(state.room_temperature, 23.1)
        self.assertEqual(state.target_temperature, 22.5)
        self.assertTrue(state.master)
        self.assertNotIn(99, [int(mode) for mode in state.available_modes])
        self.assertFalse(hasattr(state, "alarm"))
        self.assertFalse(hasattr(state, "antiFreeze"))
        self.assertFalse(hasattr(state, "coldAngle"))

    async def test_forbidden_zone_is_rejected_before_network(self):
        client, session, _, _ = await self.prepare()
        forbidden = AtHomeZone(
            zone_id=90,
            name="Restricted zone",
            temperature_step=1,
            min_temperature=10,
            max_temperature=35,
            available_modes=(AirMode.COOL,),
        )
        request_count = len(session.requests)

        with self.assertRaises(AtHomeZoneError):
            await client.async_get_zone_state(forbidden)

        self.assertEqual(len(session.requests), request_count)

    async def test_forged_metadata_for_an_allowed_id_is_rejected_before_network(self):
        client, session, _, zones = await self.prepare()
        forged = AtHomeZone(
            zone_id=zones[0].zone_id,
            name="Different zone",
            temperature_step=0.5,
            min_temperature=15,
            max_temperature=30,
            available_modes=zones[0].available_modes,
        )
        request_count = len(session.requests)

        with self.assertRaises(AtHomeZoneError):
            await client.async_get_zone_state(forged)

        self.assertEqual(len(session.requests), request_count)

    async def test_all_detail_reads_use_only_the_four_discovered_ids(self):
        client, session, _, zones = await self.prepare(
            [(200, fixture("component_master.json")) for _ in range(4)]
        )

        for zone in zones:
            await client.async_get_zone_state(zone)

        detail_requests = [
            request
            for request in session.requests
            if request["url"].endswith("/components")
        ]
        self.assertEqual(
            [request["json"]["zoneID"] for request in detail_requests],
            [1, 2, 3, 4],
        )
        self.assertTrue(
            all(request["json"]["typeID"] == 2 for request in detail_requests)
        )
        self.assertTrue(
            all(
                request["headers"]["Content-Type"].startswith(
                    "application/x-www-form-urlencoded"
                )
                for request in detail_requests
            )
        )
        self.assertTrue(all("data" not in request for request in detail_requests))
        self.assertNotIn(
            90,
            [request["json"]["zoneID"] for request in detail_requests],
        )

    async def test_temperature_steps_and_payloads(self):
        client, session, _, zones = await self.prepare(
            [
                (200, fixture("component_master.json")),
                (200, {"ok": True}),
                (200, fixture("component_slave.json")),
                (200, {"ok": True}),
            ]
        )
        half_step_state = await client.async_get_zone_state(zones[0])
        await client.async_set_temperature(zones[0], half_step_state, 23.5)
        whole_step_state = await client.async_get_zone_state(zones[1])
        await client.async_set_temperature(zones[1], whole_step_state, 22)

        writes = [request for request in session.requests if request["method"] == "PUT"]
        self.assertEqual(writes[0]["json"], {
            "zoneID": 1,
            "typeID": 2,
            "componentID": 1,
            "state": 23.5,
        })
        self.assertEqual(writes[1]["json"]["state"], 22.0)

        with self.assertRaises(AtHomeOperationError):
            await client.async_set_temperature(zones[1], whole_step_state, 22.5)
        with self.assertRaises(AtHomeOperationError):
            await client.async_set_temperature(zones[0], half_step_state, 23.25)
        with self.assertRaises(AtHomeOperationError):
            await client.async_set_temperature(zones[0], half_step_state, 31)
        with self.assertRaises(AtHomeOperationError):
            await client.async_set_temperature(zones[0], half_step_state, 14)

    async def test_temperature_rejects_state_from_another_zone_before_network(self):
        client, session, _, zones = await self.prepare(
            [(200, fixture("component_master.json"))]
        )
        state = await client.async_get_zone_state(zones[0])
        crossed_state = AtHomeZoneState(
            zone_id=zones[1].zone_id,
            on=state.on,
            room_temperature=state.room_temperature,
            target_temperature=state.target_temperature,
            min_temperature=state.min_temperature,
            max_temperature=state.max_temperature,
            mode=state.mode,
            available_modes=state.available_modes,
            master=state.master,
        )
        request_count = len(session.requests)

        with self.assertRaises(AtHomeZoneError):
            await client.async_set_temperature(zones[0], crossed_state, 23)

        self.assertEqual(len(session.requests), request_count)

    async def test_incomplete_state_fails_and_unknown_mode_is_ignored(self):
        unknown_mode = deepcopy(fixture("component_master.json"))
        unknown_mode["mode"] = 99
        unknown_mode["modes"] = [99]
        client, _, _, zones = await self.prepare(
            [(200, {"on": 1}), (200, unknown_mode)]
        )

        with self.assertRaises(AtHomeContractError):
            await client.async_get_zone_state(zones[0])
        state = await client.async_get_zone_state(zones[0])

        self.assertIsNone(state.mode)
        self.assertEqual(state.available_modes, ())

    async def test_power_and_master_mode_writes_are_narrow(self):
        client, session, _, zones = await self.prepare(
            [
                (200, {"ok": True}),
                (200, {"ok": True}),
            ]
        )

        await client.async_set_power(zones[0], False)
        master_state = fixture("component_master.json")
        state = AtHomeZoneState(
            zone_id=zones[0].zone_id,
            on=True,
            room_temperature=master_state["roomTemp"],
            target_temperature=master_state["state"],
            min_temperature=master_state["minTemp"],
            max_temperature=master_state["maxTemp"],
            mode=AirMode(master_state["mode"]),
            available_modes=tuple(
                AirMode(value)
                for value in master_state["modes"]
                if value in {1, 2, 3, 4, 5}
            ),
            master=True,
        )
        await client.async_set_mode(zones[0], state, AirMode.HEAT)

        writes = [
            request["json"]
            for request in session.requests
            if request["method"] == "PUT"
        ]
        self.assertEqual(writes[0], {
            "zoneID": 1,
            "typeID": 2,
            "componentID": 1,
            "on": 0,
        })
        self.assertEqual(writes[1], {
            "zoneID": 1,
            "typeID": 2,
            "componentID": 1,
            "mode": 3,
        })

    async def test_slave_cannot_change_mode(self):
        client, session, _, zones = await self.prepare(
            []
        )
        state = AtHomeZoneState(
            zone_id=zones[1].zone_id,
            on=False,
            room_temperature=20.4,
            target_temperature=21,
            min_temperature=15,
            max_temperature=30,
            mode=AirMode.HEAT,
            available_modes=tuple(AirMode),
            master=False,
        )
        request_count = len(session.requests)

        with self.assertRaises(AtHomeOperationError):
            await client.async_set_mode(zones[1], state, AirMode.COOL)

        self.assertEqual(len(session.requests), request_count)
        self.assertFalse(any(req["method"] == "PUT" for req in session.requests))

    async def test_unrecognized_master_value_does_not_grant_mode_control(self):
        unexpected_master = deepcopy(fixture("component_master.json"))
        unexpected_master["master"] = 2
        client, session, _, zones = await self.prepare([(200, unexpected_master)])
        state = await client.async_get_zone_state(zones[0])
        request_count = len(session.requests)

        self.assertFalse(state.master)
        with self.assertRaises(AtHomeOperationError):
            await client.async_set_mode(zones[0], state, AirMode.HEAT)
        self.assertEqual(len(session.requests), request_count)

    async def test_power_requires_a_boolean_without_sending_a_request(self):
        client, session, _, zones = await self.prepare()
        request_count = len(session.requests)

        with self.assertRaises(AtHomeOperationError):
            await client.async_set_power(zones[0], 1)  # type: ignore[arg-type]

        self.assertEqual(len(session.requests), request_count)

    async def test_every_request_is_serially_spaced(self):
        client, _, fake_time = self.make_client([LOGIN, DEVICES])

        await client.async_login("owner@example.invalid", "password")
        await client.async_get_devices()

        self.assertEqual(fake_time.sleeps, [1.1])

    async def test_non_json_error_identifies_safe_request_metadata(self):
        client, _, _ = self.make_client(
            [
                (
                    200,
                    ValueError("not JSON"),
                    {"Content-Type": "text/html; charset=utf-8"},
                )
            ]
        )

        with self.assertRaisesRegex(
            AtHomeContractError,
            r"POST /users/sign_in \(HTTP 200, content type text/html\)",
        ) as raised:
            await client.async_login("owner@example.invalid", "secret-password")

        self.assertNotIn("owner@example.invalid", str(raised.exception))
        self.assertNotIn("secret-password", str(raised.exception))

    async def test_rate_limit_honours_retry_after(self):
        client, session, fake_time = self.make_client(
            [
                (429, None, {"Retry-After": "7"}),
                LOGIN,
            ]
        )

        await client.async_login("owner@example.invalid", "password")

        self.assertEqual(len(session.requests), 2)
        self.assertEqual(fake_time.sleeps, [7.0])

    async def test_rate_limit_fallback_is_bounded(self):
        client, session, fake_time = self.make_client(
            [(429, None), (429, None), (429, None), (429, None)]
        )

        with self.assertRaises(AtHomeRateLimitError):
            await client.async_login("owner@example.invalid", "password")

        self.assertEqual(len(session.requests), 4)
        self.assertEqual(fake_time.sleeps, [5.0, 15.0, 60.0])

    async def test_retry_after_blocks_concurrent_requests_globally(self):
        client, _, fake_time = self.make_client(
            [
                (429, None, {"Retry-After": "7"}),
                LOGIN,
                LOGIN,
            ]
        )

        await asyncio.gather(
            client.async_login("owner@example.invalid", "password"),
            client.async_login("owner@example.invalid", "password"),
        )

        self.assertEqual(fake_time.sleeps[0], 7.0)
        self.assertAlmostEqual(fake_time.sleeps[1], 1.1)

    async def test_expired_token_reauthenticates_once_and_refreshes_params(self):
        renewed_login = deepcopy(LOGIN[1])
        renewed_login["user"]["authentication_token"] = "renewed-token"
        client, session, fake_time, zones = await self.prepare(
            [
                (401, None),
                (200, renewed_login),
                (200, fixture("component_master.json")),
            ]
        )

        state = await client.async_get_zone_state(zones[0])

        self.assertEqual(state.room_temperature, 23.1)
        self.assertEqual(
            session.requests[-1]["params"]["user_token"], "renewed-token"
        )
        self.assertEqual(
            sum(
                request["url"].endswith("/users/sign_in")
                for request in session.requests
            ),
            2,
        )
        self.assertTrue(all(delay >= 1.1 - 1e-9 for delay in fake_time.sleeps))

    async def test_second_expired_token_response_is_not_reauthenticated_again(self):
        renewed_login = deepcopy(LOGIN[1])
        renewed_login["user"]["authentication_token"] = "renewed-token"
        client, session, _, zones = await self.prepare(
            [(401, None), (200, renewed_login), (401, None)]
        )

        with self.assertRaises(AtHomeAuthenticationError):
            await client.async_get_zone_state(zones[0])

        self.assertEqual(
            sum(
                request["url"].endswith("/users/sign_in")
                for request in session.requests
            ),
            2,
        )

    async def test_concurrent_requests_are_serialized_and_spaced(self):
        client, _, fake_time = self.make_client([LOGIN, DEVICES, DEVICES])
        await client.async_login("owner@example.invalid", "password")

        first, second = await asyncio.gather(
            client.async_get_devices(), client.async_get_devices()
        )

        self.assertEqual(first, second)
        self.assertEqual(fake_time.sleeps, [1.1, 1.1])


if __name__ == "__main__":
    unittest.main()
