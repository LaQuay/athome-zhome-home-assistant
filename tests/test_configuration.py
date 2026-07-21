"""Tests for private zone configuration."""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from custom_components.athome_zhome.const import (
    CONF_HALF_STEP_ZONE,
    CONF_WHOLE_STEP_ZONE_1,
    CONF_WHOLE_STEP_ZONE_2,
    CONF_WHOLE_STEP_ZONE_3,
    configured_zone_steps,
    environment_zone_defaults,
)

ZONE_CONFIG = {
    CONF_HALF_STEP_ZONE: "Half-step zone",
    CONF_WHOLE_STEP_ZONE_1: "Whole-step zone one",
    CONF_WHOLE_STEP_ZONE_2: "Whole-step zone two",
    CONF_WHOLE_STEP_ZONE_3: "Whole-step zone three",
}


class ZoneConfigurationTest(unittest.TestCase):
    def test_configuration_builds_expected_steps(self) -> None:
        self.assertEqual(
            configured_zone_steps(ZONE_CONFIG),
            {
                "Half-step zone": 0.5,
                "Whole-step zone one": 1.0,
                "Whole-step zone two": 1.0,
                "Whole-step zone three": 1.0,
            },
        )

    def test_missing_or_duplicate_names_are_rejected(self) -> None:
        missing = {**ZONE_CONFIG, CONF_WHOLE_STEP_ZONE_3: ""}
        duplicate = {
            **ZONE_CONFIG,
            CONF_WHOLE_STEP_ZONE_3: ZONE_CONFIG[CONF_WHOLE_STEP_ZONE_1],
        }

        with self.assertRaises(ValueError):
            configured_zone_steps(missing)
        with self.assertRaises(ValueError):
            configured_zone_steps(duplicate)

    def test_environment_values_are_optional_defaults(self) -> None:
        environment = {
            "ATHOME_ZHOME_HALF_STEP_ZONE": "Half-step zone",
            "ATHOME_ZHOME_WHOLE_STEP_ZONE_1": "Whole-step zone one",
            "ATHOME_ZHOME_WHOLE_STEP_ZONE_2": "Whole-step zone two",
            "ATHOME_ZHOME_WHOLE_STEP_ZONE_3": "Whole-step zone three",
        }
        with patch.dict(os.environ, environment, clear=True):
            defaults = environment_zone_defaults()

        self.assertEqual(defaults, ZONE_CONFIG)


if __name__ == "__main__":
    unittest.main()
