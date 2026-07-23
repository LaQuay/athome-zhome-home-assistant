"""Config flow for At-Home Zhome."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import (
    AtHomeAuthenticationError,
    AtHomeCloudClient,
    AtHomeContractError,
    AtHomeDevice,
    AtHomeRateLimitError,
    AtHomeZoneError,
)
from .const import (
    CONF_DEVICE_ID,
    CONF_DEVICE_NAME,
    DOMAIN,
    ZONE_CONFIG_FIELDS,
    configured_zone_steps,
    environment_zone_defaults,
)


def _user_schema(defaults: dict[str, Any] | None = None) -> vol.Schema:
    """Build the account form without embedding private zone names."""

    values = {**environment_zone_defaults(), **(defaults or {})}
    fields: dict[Any, Any] = {}
    if values.get(CONF_EMAIL):
        fields[vol.Required(CONF_EMAIL, default=values[CONF_EMAIL])] = str
    else:
        fields[vol.Required(CONF_EMAIL)] = str
    fields[vol.Required(CONF_PASSWORD)] = str
    for config_key, _environment_key, _step in ZONE_CONFIG_FIELDS:
        fields[
            vol.Required(config_key, default=str(values.get(config_key, "")))
        ] = str
    return vol.Schema(fields)


class AtHomeZhomeConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Configure a legacy At-Home account without exposing arbitrary zones."""

    VERSION = 1

    def __init__(self) -> None:
        self._client: AtHomeCloudClient | None = None
        self._entry_data: dict[str, str] = {}
        self._devices: dict[str, AtHomeDevice] = {}
        self._reauth_entry = None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Authenticate and discover account webservers."""

        errors: dict[str, str] = {}
        if user_input is not None:
            self._client = None
            try:
                zone_steps = configured_zone_steps(user_input)
            except ValueError:
                errors["base"] = "invalid_zones"
            else:
                self._client = AtHomeCloudClient(
                    async_get_clientsession(self.hass),
                    zone_temperature_steps=zone_steps,
                )
                try:
                    await self._client.async_login(
                        user_input[CONF_EMAIL], user_input[CONF_PASSWORD]
                    )
                    devices = await self._client.async_get_devices()
                except AtHomeAuthenticationError:
                    errors["base"] = "invalid_auth"
                except AtHomeRateLimitError:
                    errors["base"] = "rate_limited"
                except AtHomeContractError:
                    errors["base"] = "incompatible_api"
                # Config flows must convert all transport failures to UI errors.
                except Exception:
                    errors["base"] = "cannot_connect"
                else:
                    self._entry_data = {
                        CONF_EMAIL: user_input[CONF_EMAIL],
                        CONF_PASSWORD: user_input[CONF_PASSWORD],
                        **{
                            field[0]: name
                            for field, name in zip(
                                ZONE_CONFIG_FIELDS, zone_steps, strict=True
                            )
                        },
                    }
                    self._devices = {
                        device.device_id: device for device in devices
                    }
                    if len(devices) == 1:
                        return await self._async_create_for_device(devices[0])
                    return await self.async_step_device()

        return self.async_show_form(
            step_id="user", data_schema=_user_schema(user_input), errors=errors
        )

    async def async_step_device(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Select one webserver when the account contains several."""

        if not self._devices or self._client is None:
            return await self.async_step_user()
        errors: dict[str, str] = {}
        if user_input is not None:
            device = self._devices.get(user_input[CONF_DEVICE_ID])
            if device is None:
                errors["base"] = "invalid_device"
            else:
                return await self._async_create_for_device(device)

        choices = {
            device_id: device.name for device_id, device in self._devices.items()
        }
        return self.async_show_form(
            step_id="device",
            data_schema=vol.Schema(
                {vol.Required(CONF_DEVICE_ID): vol.In(choices)}
            ),
            errors=errors,
        )

    async def _async_create_for_device(self, device: AtHomeDevice) -> ConfigFlowResult:
        """Validate the exact zone allowlist before storing the entry."""

        assert self._client is not None
        try:
            await self._client.async_discover_zones(device.device_id)
        except AtHomeZoneError:
            return self.async_show_form(
                step_id="device" if len(self._devices) > 1 else "user",
                data_schema=(
                    vol.Schema(
                        {
                            vol.Required(CONF_DEVICE_ID): vol.In(
                                {
                                    device_id: item.name
                                    for device_id, item in self._devices.items()
                                }
                            )
                        }
                    )
                    if len(self._devices) > 1
                    else _user_schema(self._entry_data)
                ),
                errors={"base": "zones_not_found"},
            )
        except AtHomeRateLimitError:
            return self.async_abort(reason="rate_limited")
        except AtHomeContractError:
            return self.async_abort(reason="incompatible_api")
        except Exception:
            return self.async_abort(reason="cannot_connect")

        await self.async_set_unique_id(device.device_id)
        self._abort_if_unique_id_configured()
        data = {
            **self._entry_data,
            CONF_DEVICE_ID: device.device_id,
            CONF_DEVICE_NAME: device.name,
        }
        return self.async_create_entry(title=device.name, data=data)

    async def async_step_reauth(
        self, entry_data: dict[str, Any]
    ) -> ConfigFlowResult:
        """Start reauthentication."""

        self._reauth_entry = self._get_reauth_entry()
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Validate and store replacement credentials."""

        errors: dict[str, str] = {}
        if user_input is not None:
            assert self._reauth_entry is not None
            try:
                zone_steps = configured_zone_steps(self._reauth_entry.data)
                client = AtHomeCloudClient(
                    async_get_clientsession(self.hass),
                    zone_temperature_steps=zone_steps,
                )
                await client.async_login(
                    user_input[CONF_EMAIL], user_input[CONF_PASSWORD]
                )
                devices = await client.async_get_devices()
                device_id = self._reauth_entry.data[CONF_DEVICE_ID]
                if not any(device.device_id == device_id for device in devices):
                    errors["base"] = "invalid_device"
                else:
                    await client.async_discover_zones(device_id)
            except AtHomeAuthenticationError:
                errors["base"] = "invalid_auth"
            except ValueError:
                errors["base"] = "invalid_zones"
            except AtHomeRateLimitError:
                errors["base"] = "rate_limited"
            except AtHomeZoneError:
                errors["base"] = "zones_not_found"
            except AtHomeContractError:
                errors["base"] = "incompatible_api"
            except Exception:
                errors["base"] = "cannot_connect"
            else:
                if not errors:
                    return self.async_update_reload_and_abort(
                        self._reauth_entry,
                        data_updates={
                            CONF_EMAIL: user_input[CONF_EMAIL],
                            CONF_PASSWORD: user_input[CONF_PASSWORD],
                        },
                    )

        default_email = (
            self._reauth_entry.data.get(CONF_EMAIL, "")
            if self._reauth_entry is not None
            else ""
        )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_EMAIL, default=default_email): str,
                    vol.Required(CONF_PASSWORD): str,
                }
            ),
            errors=errors,
        )
