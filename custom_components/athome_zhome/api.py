"""Restricted asynchronous client for the legacy At-Home Cloud API.

The public surface deliberately has no generic request or update method. Every
zone operation is checked against the four-zone allowlist both at the public
method boundary and immediately before the HTTP request is sent.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
import math
import time
from typing import Any
import unicodedata

from .const import (
    AIR_COMPONENT_ID,
    AIR_TYPE_ID,
    API_BASE_URL,
    API_VERSION_PATH,
    AirMode,
    MIN_REQUEST_GAP,
    RATE_LIMIT_RETRY_DELAYS,
    REQUEST_TIMEOUT_SECONDS,
)


class AtHomeError(Exception):
    """Base error for the At-Home API."""


class AtHomeAuthenticationError(AtHomeError):
    """The supplied credentials or token were rejected."""


class AtHomeConnectionError(AtHomeError):
    """The Cloud service could not be reached."""


class AtHomeContractError(AtHomeError):
    """The Cloud response did not match the supported contract."""


class AtHomeRateLimitError(AtHomeError):
    """The Cloud service kept rejecting requests due to rate limiting."""


class AtHomeZoneError(AtHomeError):
    """A zone was missing, duplicated, forbidden, or incompatible."""


class AtHomeOperationError(AtHomeError):
    """An otherwise valid zone does not support the requested operation."""


@dataclass(frozen=True, slots=True)
class AtHomeUser:
    """Authenticated user data retained only in memory."""

    user_id: str
    email: str
    token: str


@dataclass(frozen=True, slots=True)
class AtHomeDevice:
    """An At-Home webserver associated with the account."""

    device_id: str
    name: str


@dataclass(frozen=True, slots=True)
class AtHomeZone:
    """A whitelisted HVAC zone."""

    zone_id: int
    name: str
    temperature_step: float
    min_temperature: float
    max_temperature: float
    available_modes: tuple[AirMode, ...]


@dataclass(frozen=True, slots=True)
class AtHomeZoneState:
    """The small allowlisted subset of a zone response used by Home Assistant."""

    zone_id: int
    on: bool
    room_temperature: float | None
    target_temperature: float | None
    min_temperature: float
    max_temperature: float
    mode: AirMode | None
    available_modes: tuple[AirMode, ...]
    master: bool


class _RequestRateLimiter:
    """Serialize requests and leave a quiet period after every completion."""

    def __init__(
        self,
        gap: float,
        *,
        clock: Callable[[], float],
        sleep: Callable[[float], Awaitable[None]],
    ) -> None:
        self._gap = gap
        self._clock = clock
        self._sleep = sleep
        self._lock = asyncio.Lock()
        self._last_completed: float | None = None
        self._not_before = 0.0

    @asynccontextmanager
    async def slot(self):
        """Wait for an exclusive, correctly spaced request slot."""

        async with self._lock:
            if self._last_completed is not None:
                gap_deadline = self._last_completed + self._gap
            else:
                gap_deadline = 0.0
            remaining = max(gap_deadline, self._not_before) - self._clock()
            if remaining > 0:
                await self._sleep(remaining)
            try:
                yield
            finally:
                self._last_completed = self._clock()

    def block_for(self, delay: float) -> None:
        """Block every caller until a server-directed cooldown has elapsed."""

        self._not_before = max(self._not_before, self._clock() + delay)


def _normalise_zone_name(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    return unicodedata.normalize("NFC", value)


def _float_or_none(value: object) -> float | None:
    if value is None or value == "":
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError) as err:
        raise AtHomeContractError("A temperature value is invalid") from err
    if not math.isfinite(parsed):
        raise AtHomeContractError("A temperature value is invalid")
    return parsed


def _as_bool(value: object) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "on", "yes"}
    return bool(value)


def _is_master(value: object) -> bool:
    """Interpret only the explicit master values used by the public client."""

    if value is True or value == 1:
        return True
    return isinstance(value, str) and value.strip().lower() in {"1", "true"}


def _parse_modes(value: object) -> tuple[AirMode, ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    parsed: list[AirMode] = []
    for raw_mode in value:
        try:
            mode = AirMode(int(raw_mode))
        except (TypeError, ValueError):
            continue
        if mode not in parsed:
            parsed.append(mode)
    return tuple(parsed)


class AtHomeCloudClient:
    """A minimal, fail-closed client for the Zhome climate endpoints."""

    def __init__(
        self,
        session: Any,
        *,
        zone_temperature_steps: Mapping[str, float],
        base_url: str = API_BASE_URL,
        min_request_gap: float = MIN_REQUEST_GAP,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._session = session
        self._base_url = base_url.rstrip("/")
        self._wall_clock = wall_clock
        self._limiter = _RequestRateLimiter(
            min_request_gap, clock=clock, sleep=sleep
        )
        self._user: AtHomeUser | None = None
        self._email: str | None = None
        self._password: str | None = None
        self._known_devices: dict[str, AtHomeDevice] = {}
        self._device_id: str | None = None
        self._zones: dict[int, AtHomeZone] = {}
        self._zone_temperature_steps = dict(zone_temperature_steps)
        if len(self._zone_temperature_steps) != 4 or sorted(
            self._zone_temperature_steps.values()
        ) != [0.5, 1.0, 1.0, 1.0]:
            raise ValueError(
                "Exactly one half-degree and three whole-degree zones are required"
            )

    @property
    def zones(self) -> Mapping[int, AtHomeZone]:
        """Return a defensive copy of the authorized zones."""

        return dict(self._zones)

    async def async_login(self, email: str, password: str) -> AtHomeUser:
        """Authenticate and retain the returned token only in memory."""

        payload = await self._async_request_json(
            "POST",
            "/users/sign_in",
            json_data={"email": email, "password": password},
            allow_reauthentication=False,
        )
        if not isinstance(payload, Mapping) or not isinstance(
            payload.get("user"), Mapping
        ):
            raise AtHomeContractError("The login response has no user object")

        raw_user = payload["user"]
        try:
            user = AtHomeUser(
                user_id=str(raw_user["id"]),
                email=str(raw_user.get("email") or email),
                token=str(raw_user["authentication_token"]),
            )
        except (KeyError, TypeError) as err:
            raise AtHomeContractError("The login response is incomplete") from err
        if not user.token:
            raise AtHomeAuthenticationError("At-Home returned an empty token")

        self._email = email
        self._password = password
        self._user = user
        return user

    async def async_get_devices(self) -> tuple[AtHomeDevice, ...]:
        """Return the webservers associated with the authenticated account."""

        user = self._require_user()
        payload = await self._async_request_json(
            "GET",
            "/device_relations/",
            params={
                "format": "json",
                "user_email": user.email,
                "user_token": user.token,
            },
        )
        if not isinstance(payload, Mapping) or not isinstance(
            payload.get("device_relations"), list
        ):
            raise AtHomeContractError("The device relation response is invalid")

        devices: dict[str, AtHomeDevice] = {}
        for relation in payload["device_relations"]:
            if not isinstance(relation, Mapping) or not isinstance(
                relation.get("device"), Mapping
            ):
                continue
            raw_device = relation["device"]
            if "id" not in raw_device:
                continue
            device_id = str(raw_device["id"])
            devices[device_id] = AtHomeDevice(
                device_id=device_id,
                name=str(raw_device.get("name") or f"At-Home {device_id}"),
            )
        if not devices:
            raise AtHomeContractError(
                "No At-Home webserver is associated with the account"
            )
        self._known_devices = devices
        return tuple(devices.values())

    async def async_discover_zones(
        self, device_id: str
    ) -> tuple[AtHomeZone, ...]:
        """Discover once, retain exactly the four explicitly allowed HVAC zones."""

        if self._known_devices and device_id not in self._known_devices:
            raise AtHomeZoneError(
                "The selected webserver does not belong to the account"
            )
        self._device_id = str(device_id)
        payload = await self._async_request_json(
            "POST",
            f"{API_VERSION_PATH}/system",
            params=self._authenticated_params(),
            legacy_json_data={},
        )
        if not isinstance(payload, Mapping) or not isinstance(
            payload.get("zones"), list
        ):
            raise AtHomeContractError("The system response has no zone list")

        candidates: dict[str, list[AtHomeZone]] = {
            name: [] for name in self._zone_temperature_steps
        }
        for raw_zone in payload["zones"]:
            if not isinstance(raw_zone, Mapping):
                continue
            name = _normalise_zone_name(raw_zone.get("name"))
            if name not in self._zone_temperature_steps:
                continue
            raw_air = raw_zone.get("air")
            if not isinstance(raw_air, Mapping) or not raw_air:
                raise AtHomeZoneError(f"The allowed zone {name} has no HVAC component")
            try:
                zone_id = int(raw_zone["zoneID"])
                minimum = float(raw_air["minTemp"])
                maximum = float(raw_air["maxTemp"])
            except (KeyError, TypeError, ValueError) as err:
                raise AtHomeContractError(
                    f"The allowed zone {name} has invalid HVAC metadata"
                ) from err
            if (
                not math.isfinite(minimum)
                or not math.isfinite(maximum)
                or minimum >= maximum
            ):
                raise AtHomeContractError(
                    f"The allowed zone {name} has invalid temperature limits"
                )
            candidates[name].append(
                AtHomeZone(
                    zone_id=zone_id,
                    name=name,
                    temperature_step=self._zone_temperature_steps[name],
                    min_temperature=minimum,
                    max_temperature=maximum,
                    available_modes=_parse_modes(raw_air.get("modes")),
                )
            )

        invalid_names = [
            name for name, matches in candidates.items() if len(matches) != 1
        ]
        if invalid_names:
            raise AtHomeZoneError(
                "Each configured zone must exist exactly once"
            )

        zones = tuple(
            candidates[name][0] for name in self._zone_temperature_steps
        )
        if len({zone.zone_id for zone in zones}) != len(zones):
            raise AtHomeZoneError("The four allowed zones must have distinct IDs")
        self._zones = {zone.zone_id: zone for zone in zones}
        return zones

    async def async_get_zone_state(self, zone: AtHomeZone) -> AtHomeZoneState:
        """Read one authorized HVAC zone."""

        authorized = self._require_authorized_zone(zone)
        payload = await self._async_request_json(
            "POST",
            f"{API_VERSION_PATH}/components",
            params=self._authenticated_params(),
            legacy_json_data={
                "zoneID": authorized.zone_id,
                "typeID": AIR_TYPE_ID,
            },
        )
        self._require_authorized_zone(authorized)
        if isinstance(payload, list) and len(payload) == 1:
            payload = payload[0]
        if not isinstance(payload, Mapping):
            raise AtHomeContractError("The HVAC component response is invalid")
        required_keys = {"on", "state", "roomTemp", "mode"}
        if not required_keys.issubset(payload):
            raise AtHomeContractError("The HVAC component response is incomplete")

        minimum = _float_or_none(payload.get("minTemp"))
        maximum = _float_or_none(payload.get("maxTemp"))
        effective_minimum = (
            minimum if minimum is not None else authorized.min_temperature
        )
        effective_maximum = (
            maximum if maximum is not None else authorized.max_temperature
        )
        if effective_minimum >= effective_maximum:
            raise AtHomeContractError("The HVAC temperature limits are invalid")
        mode: AirMode | None = None
        if payload.get("mode") is not None:
            try:
                mode = AirMode(int(payload["mode"]))
            except (TypeError, ValueError):
                mode = None

        return AtHomeZoneState(
            zone_id=authorized.zone_id,
            on=_as_bool(payload.get("on")),
            room_temperature=_float_or_none(payload.get("roomTemp")),
            target_temperature=_float_or_none(payload.get("state")),
            min_temperature=effective_minimum,
            max_temperature=effective_maximum,
            mode=mode,
            available_modes=(
                _parse_modes(payload.get("modes"))
                if "modes" in payload
                else authorized.available_modes
            ),
            master=_is_master(payload.get("master")),
        )

    async def async_set_temperature(
        self,
        zone: AtHomeZone,
        state: AtHomeZoneState,
        temperature: float,
    ) -> None:
        """Set a target temperature after range and per-zone step validation."""

        authorized = self._require_authorized_zone(zone)
        if state.zone_id != authorized.zone_id:
            raise AtHomeZoneError("The supplied state belongs to another zone")
        value = float(temperature)
        if not state.min_temperature <= value <= state.max_temperature:
            raise AtHomeOperationError(
                "The target temperature is outside the zone limits"
            )
        steps = (value - state.min_temperature) / authorized.temperature_step
        if not math.isclose(steps, round(steps), abs_tol=1e-7):
            raise AtHomeOperationError(
                f"{authorized.name} requires "
                f"{authorized.temperature_step:g} °C increments"
            )
        await self._async_put_component(authorized, "state", value)

    async def async_set_mode(
        self, zone: AtHomeZone, state: AtHomeZoneState, mode: AirMode
    ) -> None:
        """Set an active mode on an authorized master zone."""

        authorized = self._require_authorized_zone(zone)
        if state.zone_id != authorized.zone_id:
            raise AtHomeZoneError("The supplied state belongs to another zone")
        if not state.master:
            raise AtHomeOperationError("Only a master zone can change HVAC mode")
        if mode is AirMode.STOP or mode not in state.available_modes:
            raise AtHomeOperationError("The requested HVAC mode is not available")
        await self._async_put_component(authorized, "mode", int(mode))

    async def async_set_power(self, zone: AtHomeZone, on: bool) -> None:
        """Turn one authorized HVAC zone on or off."""

        if not isinstance(on, bool):
            raise AtHomeOperationError("Power state must be a boolean")
        await self._async_put_component(
            self._require_authorized_zone(zone), "on", 1 if on else 0
        )

    async def _async_put_component(
        self, zone: AtHomeZone, property_name: str, value: float | int
    ) -> None:
        if property_name not in {"state", "mode", "on"}:
            raise AtHomeOperationError("The requested component property is forbidden")
        authorized = self._require_authorized_zone(zone)
        await self._async_request_json(
            "PUT",
            f"{API_VERSION_PATH}/components",
            params=self._authenticated_params(),
            legacy_json_data={
                "zoneID": authorized.zone_id,
                "typeID": AIR_TYPE_ID,
                "componentID": AIR_COMPONENT_ID,
                property_name: value,
            },
        )

    def _require_user(self) -> AtHomeUser:
        if self._user is None:
            raise AtHomeAuthenticationError("The At-Home client is not authenticated")
        return self._user

    def _authenticated_params(self) -> dict[str, str]:
        user = self._require_user()
        if self._device_id is None:
            raise AtHomeContractError("No At-Home webserver has been selected")
        return {
            "device_id": self._device_id,
            "user_email": user.email,
            "user_id": user.user_id,
            "user_token": user.token,
        }

    def _require_authorized_zone(self, zone: AtHomeZone) -> AtHomeZone:
        authorized = self._zones.get(zone.zone_id)
        if authorized is None or authorized != zone:
            raise AtHomeZoneError("The requested zone is not authorized")
        return authorized

    async def _async_request_json(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, object] | None = None,
        json_data: Mapping[str, object] | None = None,
        legacy_json_data: Mapping[str, object] | None = None,
        allow_reauthentication: bool = True,
    ) -> Any:
        reauthenticated = False
        while True:
            try:
                return await self._async_request_with_rate_limit_retries(
                    method,
                    path,
                    params=params,
                    json_data=json_data,
                    legacy_json_data=legacy_json_data,
                )
            except AtHomeAuthenticationError:
                if (
                    not allow_reauthentication
                    or reauthenticated
                    or self._email is None
                    or self._password is None
                ):
                    raise
                reauthenticated = True
                await self.async_login(self._email, self._password)
                if params is not None:
                    user = self._require_user()
                    refreshed = dict(params)
                    refreshed["user_email"] = user.email
                    refreshed["user_token"] = user.token
                    if "user_id" in refreshed:
                        refreshed["user_id"] = user.user_id
                    params = refreshed

    async def _async_request_with_rate_limit_retries(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, object] | None,
        json_data: Mapping[str, object] | None,
        legacy_json_data: Mapping[str, object] | None,
    ) -> Any:
        for attempt in range(len(RATE_LIMIT_RETRY_DELAYS) + 1):
            status, _headers, payload = await self._async_single_request(
                method,
                path,
                params=params,
                json_data=json_data,
                legacy_json_data=legacy_json_data,
                rate_limit_fallback=(
                    RATE_LIMIT_RETRY_DELAYS[attempt]
                    if attempt < len(RATE_LIMIT_RETRY_DELAYS)
                    else None
                ),
            )
            if status != 429:
                return payload
            if attempt == len(RATE_LIMIT_RETRY_DELAYS):
                raise AtHomeRateLimitError(
                    "At-Home rejected repeated rate-limited requests"
                )
        raise AtHomeRateLimitError("At-Home request retry limit reached")

    async def _async_single_request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, object] | None,
        json_data: Mapping[str, object] | None,
        legacy_json_data: Mapping[str, object] | None,
        rate_limit_fallback: float | None,
    ) -> tuple[int, Mapping[str, str], Any]:
        url = f"{self._base_url}{path}"
        if json_data is not None and legacy_json_data is not None:
            raise AtHomeContractError("A request cannot contain two body encodings")
        request_kwargs: dict[str, object] = {
            "params": dict(params or {}),
            "headers": {"Accept": "application/json, text/plain, */*"},
            "timeout": REQUEST_TIMEOUT_SECONDS,
        }
        if json_data is not None:
            request_kwargs["json"] = dict(json_data)
            request_kwargs["headers"] = {
                **request_kwargs["headers"],
                "Content-Type": "application/json",
            }
        elif legacy_json_data is not None:
            # The legacy web client sends a JSON body while declaring a form
            # content type. Zhome depends on this exact, non-standard contract.
            request_kwargs["json"] = dict(legacy_json_data)
            request_kwargs["headers"] = {
                **request_kwargs["headers"],
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            }
        try:
            async with self._limiter.slot():
                async with self._session.request(
                    method,
                    url,
                    **request_kwargs,
                ) as response:
                    status = int(response.status)
                    headers = {
                        str(key).lower(): str(value)
                        for key, value in response.headers.items()
                    }
                    if status == 401:
                        raise AtHomeAuthenticationError("At-Home rejected the session")
                    if status == 429:
                        if rate_limit_fallback is not None:
                            self._limiter.block_for(
                                self._retry_after_delay(
                                    headers.get("retry-after"),
                                    fallback=rate_limit_fallback,
                                )
                            )
                        return status, headers, None
                    if status >= 400:
                        raise AtHomeConnectionError(
                            f"At-Home returned HTTP status {status}"
                        )
                    try:
                        payload = await response.json(content_type=None)
                    except Exception as err:
                        media_type = (
                            headers.get("content-type", "unknown")
                            .split(";", maxsplit=1)[0]
                            .strip()
                            or "unknown"
                        )
                        raise AtHomeContractError(
                            "At-Home returned a non-JSON response for "
                            f"{method.upper()} {path} "
                            f"(HTTP {status}, content type {media_type})"
                        ) from err
                    return status, headers, payload
        except AtHomeError:
            raise
        except Exception as err:
            raise AtHomeConnectionError("Could not reach At-Home Cloud") from err

    def _retry_after_delay(self, value: object, *, fallback: float) -> float:
        """Parse either form of the standard Retry-After response header."""

        if value is None:
            return fallback
        try:
            delay = float(value)
            return delay if math.isfinite(delay) and delay >= 0 else fallback
        except (TypeError, ValueError):
            try:
                retry_at = parsedate_to_datetime(str(value))
                delay = retry_at.timestamp() - self._wall_clock()
                return max(0.0, delay) if math.isfinite(delay) else fallback
            except (TypeError, ValueError, OverflowError):
                return fallback
