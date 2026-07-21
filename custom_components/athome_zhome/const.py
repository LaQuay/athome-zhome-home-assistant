"""Constants for the At-Home Zhome integration."""

from collections.abc import Mapping
from enum import IntEnum
import os
import unicodedata

DOMAIN = "athome_zhome"

API_BASE_URL = "https://athome.airzonecloud.com"
API_VERSION_PATH = "/api/v1"
AIR_TYPE_ID = 2
AIR_COMPONENT_ID = 1

CONF_DEVICE_ID = "device_id"
CONF_DEVICE_NAME = "device_name"
CONF_HALF_STEP_ZONE = "half_step_zone"
CONF_WHOLE_STEP_ZONE_1 = "whole_step_zone_1"
CONF_WHOLE_STEP_ZONE_2 = "whole_step_zone_2"
CONF_WHOLE_STEP_ZONE_3 = "whole_step_zone_3"

MIN_REQUEST_GAP = 1.1
POLL_INTERVAL_SECONDS = 60
REQUEST_TIMEOUT_SECONDS = 15
RATE_LIMIT_RETRY_DELAYS = (5.0, 15.0, 60.0)

ZONE_CONFIG_FIELDS = (
    (CONF_HALF_STEP_ZONE, "ATHOME_ZHOME_HALF_STEP_ZONE", 0.5),
    (CONF_WHOLE_STEP_ZONE_1, "ATHOME_ZHOME_WHOLE_STEP_ZONE_1", 1.0),
    (CONF_WHOLE_STEP_ZONE_2, "ATHOME_ZHOME_WHOLE_STEP_ZONE_2", 1.0),
    (CONF_WHOLE_STEP_ZONE_3, "ATHOME_ZHOME_WHOLE_STEP_ZONE_3", 1.0),
)


def configured_zone_steps(data: Mapping[str, object]) -> dict[str, float]:
    """Build the exact four-zone allowlist from private configuration data."""

    result: dict[str, float] = {}
    for config_key, _environment_key, step in ZONE_CONFIG_FIELDS:
        raw_name = data.get(config_key)
        if not isinstance(raw_name, str) or not raw_name.strip():
            raise ValueError("All four configured zone names are required")
        name = unicodedata.normalize("NFC", raw_name.strip())
        if name in result:
            raise ValueError("Configured zone names must be unique")
        result[name] = step
    return result


def environment_zone_defaults() -> dict[str, str]:
    """Return optional zone-name defaults from the process environment."""

    return {
        config_key: os.environ.get(environment_key, "").strip()
        for config_key, environment_key, _step in ZONE_CONFIG_FIELDS
    }


class AirMode(IntEnum):
    """Modes used by the At-Home HVAC API."""

    STOP = 1
    COOL = 2
    HEAT = 3
    FAN = 4
    DRY = 5
