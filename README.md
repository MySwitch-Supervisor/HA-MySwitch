# MySwitch

Control and monitor MySwitch V2 smart relays (MQTT topics
`my_switch_kh/<serial>/...`) directly from Home Assistant — no cloud, no
extra broker, no firmware changes. Devices publish
straight to HA's own MQTT broker, and the integration drives the relay,
timer and device configuration over the same MQTT topics.

[![GitHub Release](https://img.shields.io/github/release/MySwitch-Supervisor/HA-MySwitch?style=for-the-badge)](https://github.com/MySwitch-Supervisor/HA-MySwitch/releases)
[![Downloads](https://img.shields.io/github/downloads/MySwitch-Supervisor/HA-MySwitch/total?style=for-the-badge&label=Downloads)](https://github.com/MySwitch-Supervisor/HA-MySwitch/releases)

## Features

- **Local push** — live state on every MQTT message (QoS 1); no polling, no cloud.
- **Auto-discovery** — devices announcing on `my_switch_kh/<serial>/info/tx`
  show up on the Integrations page without any manual entry; the setup flow
  also scans the broker (retained `info/tx` / `config/rx`, live keepalives)
  and offers every found device.
- **Energy monitoring** — power (W), session energy (kWh) and line voltage
  sensor entities, straight from the relay.
- **Eco / safety / over-current** — the water-heater protections built into
  the firmware are exposed as binary sensors, so you can see *why* the
  element switched off.
- **Configurable from HA** — device type (Water Heater / Timer), timezone,
  safety cut-off and device name are first-class entities or services;
  changes are written to the device's retained `config/rx` document.
- **Scheduling is up to Home Assistant** — use native schedules and
  automations on the power switch; the firmware's own schedule slots are
  deliberately not exposed, and the device-side manual countdown stays off
  (toggles always carry `duration: 0`), so the relay only turns off when
  HA says so.
- **Diagnostics** — one click on the device page downloads the full entry
  state, the last device payload and the LWT status.

## Entities

All entities are created per device (entity names are prefixed with the
device name, *MySwitch \<name\>*, automatically).

| Domain | Entity | What it does |
| --- | --- | --- |
| `switch` | Power | The relay. On/off sends a toggle command to the firmware (the firmware has no absolute ON/OFF command; it inverts the real relay state). After a Home Assistant restart the last known state is restored, because the firmware only publishes relay state on changes (see below). |
| `sensor` | Power consumption | Live power draw in W (`measurement`). |
| `sensor` | Session energy | Energy used since the last relay ON in kWh (the firmware resets it on every ON). |
| `sensor` | Line voltage | Measured mains voltage in V. |
| `sensor` | Wi-Fi signal | RSSI, diagnostic entity. |
| `sensor` | Firmware version | Firmware version string, diagnostic entity. |
| `binary_sensor` | Eco mode | Firmware eco task active — for water heaters this means the element current stayed below 5 A for 10 s and the output was cut. |
| `binary_sensor` | Safety cut-off | Firmware safety timeout tripped. |
| `binary_sensor` | Over current | Output current above the configured maximum. |
| `binary_sensor` | Power outage reported | Device reported a mains outage, diagnostic entity. |
| `number` | Safety cut-off | Firmware safety timeout in minutes — the longest the element may heat continuously before the firmware trips the *Safety cut-off* protection. The counter resets whenever the output opens, so this is a continuous-on fuse, not a per-day budget. The 60 min factory default is too short for large water heaters (a 160 L unit takes roughly 2–2.5 h from cold — set ~150–240 min). Only enforced in **Water Heater** mode. |
| `select` | Device type | `Water Heater` or `Timer`. Re-publishes the full firmware config. |
| `select` | Timezone | Signed whole-hour UTC offset stored in the firmware (EU summer time is applied by the firmware on top). |

### Services

| Service | Fields | Description |
| --- | --- | --- |
| `my_switch.set_device_name` | `entry_id` (required), `name` (required) | Rename the device; re-publishes the full retained configuration to the firmware. |

```yaml
script:
  rename_boiler:
    sequence:
      - service: my_switch.set_device_name
        data:
          name: "Boiler"
        # entry_id: the config entry of the device to rename
```

### Options

| Option | Default | Description |
| --- | --- | --- |
| Availability timeout (seconds) | 90 | A device is considered offline when no keepalive or status message arrived within this window (firmware keepalive is 30 s). |
| Publish full configuration when starting | on | Whenever Home Assistant starts: if the broker already holds the device's retained `config/rx`, it is adopted, then re-published carrying the device's broker pair. Only a device with **no** stored config receives a fresh document. Every document the integration publishes carries the pair (**1883** port by default) when a broker the device can reach can be determined, so a device (re)boot always points it back at this broker even if its retained document still names the cloud broker. |
| Device broker host | (empty) | Pins the broker *host* the device must dial (the port stays the one entered at pairing). When empty the address is **derived**: the MQTT integration's own broker host — except that single-label internal names (e.g. the HAOS *Mosquitto broker* add-on's `core-mosquitto`, which only resolves inside Docker) are replaced by the machine's LAN IP from Home Assistant's network settings. If no address a device can resolve can be determined, the `mqttServer`/`mqttPort` pair is **omitted** from the document entirely instead of pointing the device at a name it cannot reach. |

Change them via *Settings → Devices & Services → MySwitch → Configure*.

**Legacy entries (added before v1.2.0)** have no broker of their own and rely
on the derived fallback above. For those, the integration creates a
[Repairs](https://www.home-assistant.io/integrations/repairs/) notification
(*Settings → Repairs*, "MySwitch \&lt;serial&gt;: broker not set for the
device") whose fix flow asks for the host the device should dial —
typically the machine's LAN IP — stores it as *Device broker host* and
re-publishes the device configuration immediately, so the fix takes effect
on the device's next MQTT (re)connect without a restart. The notice
disappears as soon as an explicit broker host is set (fix flow or options).

## Requirements

- Home Assistant **2026.11.0** or later.
- The [MQTT integration](https://www.home-assistant.io/integrations/mqtt/)
  set up and connected to a broker the device can reach.
- When you add a device, the integration asks for the **broker host and
  port the device itself must reach** (pre-filled: your MQTT integration's
  broker host when it is LAN-resolvable, otherwise the machine's LAN IP;
  port **1883**) and stores that pair in the device's
  retained configuration, re-publishing it on every change — so the device
  is permanently pointed at your local broker without using its web
  portal. Factory-fresh mySwitch V2 units default to the mySwitch cloud
  broker; pairing with this integration moves them off it.
- Device firmware publishing on `my_switch_kh/<serial>/...` topics (QoS 1).

## How it works

The device firmware and Home Assistant talk through the broker only:

```text
my_switch_kh/<serial>/info/tx      device info (retained)
my_switch_kh/<serial>/status/tx    live status (relay, power, protections)
my_switch_kh/<serial>/manual/rx    relay & timer commands (HA -> device)
my_switch_kh/<serial>/config/rx    15-key retained config document (HA -> device)
my_switch_kh/<serial>/keepalive    30 s liveness heartbeat (device -> HA)
```

Scheduling is intentionally left to Home Assistant: automate the `switch`
entity with native schedules/automations — the firmware's 14 schedule slots
are not part of this integration. If the firmware still has legacy schedule
slots configured from the companion app, they keep running on the device;
clear them in the app if you want scheduling to live solely in Home
Assistant.

<!-- ha-marketplace:exclude-start -->
## Installation

### Marketplace (recommended)

[![Open your Home Assistant instance and open a repository inside the Home Assistant Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=MySwitch-Supervisor&repository=HA-MySwitch&category=integration)

Install the repository in the Marketplace, then start the setup:

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=my_switch)

### HACS

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=MySwitch-Supervisor&repository=HA-MySwitch&category=integration)

### Manual

1. Download `my_switch-ha-<version>.zip` from the
   [latest release](https://github.com/MySwitch-Supervisor/HA-MySwitch/releases).
2. Extract it into Home Assistant's config directory so you end up with
   `config/custom_components/my_switch/`.
3. Restart Home Assistant.

## Configuration

1. *Settings → Devices & Services → Add Integration* → **MySwitch**.
   The setup flow scans the broker (retained `info/tx` / `config/rx`
   messages or live keepalives) and offers every device it finds — the
   serial number is read from the MQTT topic, so you do not need to read
   anything off the device.
2. If nothing is found, choose **Enter serial manually**: the serial is the
   12-character hexadecimal WiFi MAC address (colons/dashes optional). It
   can be read from the `my_switch_kh/<serial>/info/tx` topic, from the
   `macAddress` field of the info payload, or from your router's
   connected-clients list.
3. Devices that announce themselves on the broker afterwards are offered
   automatically on the Integrations page — just confirm to add them.
<!-- ha-marketplace:exclude-end -->

## Troubleshooting

| Symptom | Cause / fix |
| --- | --- |
| Everything shows *unavailable* | The device is offline: no keepalive or status message within the availability timeout (default 90 s). Check the device's broker connection and *Settings → Devices & Services → MQTT*. |
| Relay switches itself off ~10 s after turning on | **Eco mode**: in Water Heater mode the firmware cuts the element when its current stays below 5 A (element not heating, no load). The *Eco mode* binary sensor turns on and the coordinator logs it. Switch the device type to **Timer** if the output should latch. |
| Firmware schedules still fire | This integration does not expose the firmware's 14 schedule slots; slots programmed via the companion app keep running on the device. Clear them in the app, or disable them in the device config. |
| Info sensors (Wi-Fi, firmware version) are empty | The firmware publishes `info/tx` once per connection; they fill in after the device next (re)connects. |
| `mqttServer` / `mqttPort` changes do nothing immediately | Those two config fields only take effect when the device re-initialises its MQTT client, i.e. on the next reboot. |
| I need details for a bug report | *Settings → Devices & Services → MySwitch → (device) → Download diagnostics* — includes the full entry state, the last device payload and the LWT status, with credentials redacted. |

Enable debug logging for deeper inspection:

```yaml
logger:
  default: warn
  logs:
    custom_components.my_switch: debug
```

## Uninstalling

1. Remove every MySwitch config entry (*Settings → Devices & Services →
   MySwitch → ⋮ → Delete*) and restart Home Assistant.
2. Delete the `custom_components/my_switch/` folder.

## Developer notes

- Repository layout follows the
  [Marketplace repository structure](https://contributors.home-assistant.io/marketplace/reference/repository-structure/):
  one integration in `custom_components/my_switch/`, `hacs.json` in the
  repo root, everything the integration needs inside its own folder.
- Integration internals:

  ```
  custom_components/my_switch/
    __init__.py       entry lifecycle, MQTT discovery, repairs sync, service
    broker.py         device-broker resolution (pairing, options, LAN-IP fallback)
    repairs.py        fix flow for the missing-device-broker issue
    coordinator.py    MQTT subscriptions, device state, availability/LWT
    models.py         firmware payload models + 15-key config document
    config_flow.py    user (broker scan) / discovery flows + options flow
    platforms         sensor, switch, binary_sensor, number, select
    diagnostics.py    config-entry diagnostics (full device state)
    services.yaml     service documentation for the HA UI
    strings.json      UI strings (translations/en.json mirrors it)
  ```

- The firmware config document, MQTT protocol and coordinator behaviour
  are documented in `docs/` (`MQTT_PROTOCOL.md`).
- Release process: bump the `version` in `manifest.json`, tag the release —
  the tag and the manifest version must match for the Marketplace. CI
  validates the integration with `hassfest` and the HACS action on every
  push and pull request.

## License

[MIT](LICENSE)
