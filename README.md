# At-Home Zhome for Home Assistant

An unofficial Home Assistant integration for the legacy At-Home Zhome Cloud
service. It provides deliberately restricted climate control for four named
zones and does not use the local API available on newer Airzone webservers.

> [!WARNING]
> This project relies on the undocumented contract used by the legacy
> `https://athome.airzonecloud.com/athome/` web application. The provider can
> change or discontinue that service without notice.

## Supported entities

The integration accepts exactly four user-configured zones:

| Configuration slot | Target temperature step |
|--------------------|------------------------:|
| Half-step zone     |                  0.5 °C |
| Whole-step zone 1  |                    1 °C |
| Whole-step zone 2  |                    1 °C |
| Whole-step zone 3  |                    1 °C |

Each zone creates:

- One `climate` entity with room temperature, target temperature, power, and
  the modes reported by the Cloud API.
- One independent room-temperature sensor suitable for Home Assistant history,
  graphs, and long-term statistics.

Mode changes are available only when the API explicitly marks that same zone as
a master zone. Commands are never redirected through a different zone.

## Deliberate restrictions

The client rejects every detailed read or write for a zone outside the exact
allowlist above. It does not expose fan speed, presets, advanced settings,
antifreeze, air angles, schedules, scenes, Disable, or alarm-related features.

Requests are serialized globally and separated by at least 1.1 seconds after
the previous request completes. State polling runs every 60 seconds. A write is
followed by a refresh of that zone only.

## Requirements

- Home Assistant 2026.7.0 or newer.
- A working account for the legacy At-Home Cloud web application.
- Internet access from Home Assistant.

## Installation with HACS

1. Open HACS in Home Assistant.
2. Open the top-right menu and select **Custom repositories**.
3. Add `https://github.com/LaQuay/athome-zhome-home-assistant` with category
   **Integration**.
4. Install **At-Home Zhome Climate**.
5. Restart Home Assistant.
6. Open **Settings → Devices & services → Add integration** and search for
   **At-Home Zhome Climate**.

## Manual installation

Copy `custom_components/athome_zhome` into
`/config/custom_components/athome_zhome` on the Home Assistant host, then
restart Home Assistant.

## Configuration and security

The config flow asks for the At-Home email address, password, and four exact
zone names. Assign the zone that supports half-degree changes to the 0.5 °C
field and the other three zones to the 1 °C fields. The values are stored only
in the local Home Assistant config entry.

These process environment variables can provide optional defaults:

```text
ATHOME_ZHOME_HALF_STEP_ZONE
ATHOME_ZHOME_WHOLE_STEP_ZONE_1
ATHOME_ZHOME_WHOLE_STEP_ZONE_2
ATHOME_ZHOME_WHOLE_STEP_ZONE_3
```

See [`.env.example`](.env.example). Home Assistant does not automatically load
the repository's `.env` file; Home Assistant OS users should enter the values
in the config flow. Container deployments may explicitly expose the variables
to the Home Assistant process. A future CLI can load the ignored local `.env`.

The config flow also offers a device selector when the account contains more
than one webserver. The Cloud session token remains in memory; the Home
Assistant config entry stores the credentials required to authenticate again
after a restart.

Never include credentials, session tokens, unredacted API responses, or Home
Assistant diagnostic archives in an issue. Automated tests use anonymized
fixtures and never contact the Cloud service.

For a safe first test, configure the integration and verify the eight entities
without changing power, mode, or target temperature.

## Development

Run the offline test suite with:

```shell
python -m unittest discover -s tests -v
```

Compile all Python sources with:

```shell
python -m compileall -q custom_components tests
```

The repository is intended to gain a reusable Python client and CLI later. The
shared client will remain the single implementation used by both the CLI and
the Home Assistant integration.

## Further work

- Add optional safe zone discovery to the config flow. It may read the general
  system inventory and present HVAC zone names as candidates, but it must not
  request details for any candidate until the user explicitly selects it.
- Require the user to confirm exactly four discovered zones and identify the
  zone that supports 0.5 °C target-temperature steps. The API contract observed
  so far does not expose enough metadata to infer that step safely.
- Keep manual zone-name entry as a fallback and freeze the selected allowlist
  before the first detailed zone request.
- Extract the Cloud client into a shared Python package and add the planned CLI.

## Disclaimer

This project is not affiliated with or endorsed by Airzone, Zhome, or their
respective owners. Product names and trademarks belong to their owners.

## License

MIT License. See [LICENSE](LICENSE).
