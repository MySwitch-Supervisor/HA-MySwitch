# Home Assistant Research

Research performed for building the MySwitch Home Assistant integration without the
production cloud. All facts below were verified against the official Home Assistant
documentation, the current `dev` source of `homeassistant/core`, and the HACS
documentation on **2026.11** (current stable release: **2026.11.3**).

This integration is developed and tested against **Home Assistant 2026.11.3**
(Python >= 3.14.2). The manifest sets a lower `homeassistant-version` floor
(2025.1.0) so that older installs keep working, but every API used in this package
was verified against the 2026.11.x source listed below.

## Sources consulted

| # | URL | What was taken from it |
|---|-----|------------------------|
| 1 | https://github.com/home-assistant/core/releases | Latest stable release is 2026.11.3. |
| 2 | https://raw.githubusercontent.com/home-assistant/core/2026.11.3/pyproject.toml | `requires-python = ">=3.14.2"` for 2026.11.3; pinned dependency set. |
| 3 | https://raw.githubusercontent.com/home-assistant/core/dev/homeassistant/components/mqtt/__init__.py | Public MQTT API: `async_subscribe`, `async_publish`, `async_wait_for_mqtt_client`, `is_connected`, `mqtt_config_entry_enabled`, `async_subscribe_connection_status`, `ReceiveMessage`, `MQTT`. |
| 4 | https://raw.githubusercontent.com/home-assistant/core/dev/homeassistant/components/mqtt/client.py | `async_publish(hass, topic, payload, qos=0, retain=False, encoding="utf-8", *, message_expiry_interval=None)`. `async_subscribe(hass, topic, msg_callback, qos, encoding) -> CALLBACK_TYPE` (returns callable unsubscribe). Callback receives `ReceiveMessage` (dataclass: `topic`, `payload`, `qos`, `retain`, `subscription_topic`, `timestamp`) and may be sync or async. When the MQTT integration is not set up, `async_subscribe`/`async_publish` raise `HomeAssistantError` (the old `MQTTUnavailable` exception no longer exists). Retained messages are deduplicated per topic per subscription. |
| 5 | https://raw.githubusercontent.com/home-assistant/core/dev/homeassistant/components/mqtt/util.py | `async_wait_for_mqtt_client(hass) -> bool` (waits up to 50 s for the MQTT client to be available, used to gate config flow), `mqtt_config_entry_enabled(hass)`, `valid_subscribe_topic` / `valid_publish_topic` validators. |
| 6 | https://developers.home-assistant.io/docs/creating_integration_config_flow/ (+ core `config_entries.py` source) | Config flow with `unique_id`, `_async_abort_entries_match`, `VolIn`, options flow, `DataUpdateCoordinator`-adjacent setup pattern for config-entry MQTT integrations. |
| 7 | https://developers.home-assistant.io/docs/creating_integration_diagnostics/ | Diagnostics platform pattern (`async_get_config_entry_diagnostics`). |
| 8 | https://developers.home-assistant.io/docs/core/entity/switch/ , .../sensor/ , .../binary_sensor/ , .../number/ , .../select/ , .../time/ | Native entity platforms. In particular: **time** platform (`homeassistant.components.time.TimeEntity` / `TimeEntityDescription`, `time.set_value` service — verified from core source `homeassistant/components/time/__init__.py` and `entity.py`) is used for schedule times. |
| 9 | https://developers.home-assistant.io/docs/core/entity/calendar/ | Calendar entity platform. **Decision: NOT used for schedules** (see below). |
| 10 | https://developers.home-assistant.io/docs/core/energy/ (Energy dashboard docs + `sensor.py` device class registry) | Energy Dashboard eligibility: `sensor.device_class = energy`, `state_class = total_increasing`, unit kWh; unique id must be stable. Used for the session-energy sensor. |
| 11 | https://developers.home-assistant.io/docs/internationalization/ | `strings.json` / `translations/en.json` structure for config flow, options flow, services, and entity translations; `icons.json` for service/entity icons. |
| 12 | https://developers.home-assistant.io/docs/creating_integration_services/ | `services.yaml` + `async_register_services` (current pattern: register entry-level services in `__init__.py`). |
| 13 | https://hacs.xyz/docs/publish/integration/ | HACS integration requirements: repo root must contain `custom_components/my_switch/`, `hacs.json`, `README.md`; manifest must define `domain`, `documentation`, `issue_tracker`, `codeowners`, `name`, `version`; brand assets required (`brand/my_switch/icon.png`); one integration per repo. Note: HACS is built into Home Assistant as the Marketplace from 2026.11. |
| 14 | https://developers.home-assistant.io/docs/creating_integration_manifest/ (+ hassfest rules in core) | Manifest keys: `domain`, `name`, `version`, `documentation`, `issue_tracker`, `codeowners`, `config_flow: true`, `dependencies: ["mqtt"]`, `iot_class: "local_push"`, `log_level`, `homeassistant-version`. |
| 15 | Home Assistant quality scale checklist (`docs/quality_scale`) | Checklist used as acceptance criteria: config flow, options flow, diagnostics, unique IDs on every entity, device registry entries, translations, energy dashboard support where applicable, icon usage, no unnecessary third-party deps, tests. |

## Key API decisions (verified from core source, not docs alone)

These are the exact import paths / signatures used by the integration, verified
against `homeassistant/core` `dev` (2026.11.x):

```python
from homeassistant.components.mqtt import (
    MQTT,
    async_publish,
    async_subscribe,
    async_wait_for_mqtt_client,
    is_connected,
)
```

* `async_subscribe(hass, topic, msg_callback, qos=1) -> CALLBACK_TYPE`
  — return value is the unsubscribe callable. `msg_callback(msg: ReceiveMessage)`
  may be a plain sync function; it runs on the main loop and must not block.
  **Retained** messages are delivered once at subscribe time (the mock in tests
  reproduces this), which is how HA reads the retained `info/tx` and the cloud's
  retained `config/rx`.
* `async_publish(hass, topic, payload: str | bytes, qos=1, retain=False, encoding="utf-8")`
  — raises `HomeAssistantError` if MQTT is not set up (guard with
  `async_wait_for_mqtt_client` / `is_connected` where needed).
* `async_wait_for_mqtt_client(hass) -> bool` — used in `config_flow` to make the
  user step wait until MQTT is usable (50 s timeout).
* Entity platforms imported as e.g.
  `from homeassistant.components.switch import SwitchEntity`,
  `from homeassistant.components.sensor import SensorEntity, SensorDeviceClass, SensorStateClass`,
  `from homeassistant.components.time import TimeEntity, TimeEntityDescription`
  (confirmed present in core 2026.x; the `time` component re-exports the base classes
  from `homeassistant/components/time/entity.py`).
* `DataUpdateCoordinator` from `homeassistant.helpers.update_coordinator` is used with
  a *local* refresh cycle (no network I/O): it re-evaluates liveness (keepalive
  watermark) and re-exposes cached state to entities. All real state changes come in
  through the MQTT message callbacks, which call `coordinator.async_set_updated_data`.

## Platform mapping decision

| MySwitch capability | HA platform | Rationale |
|---|---|---|
| Relay output | `switch` | Single binary output; ON/OFF via toggle semantics (see MQTT_PROTOCOL.md). |
| Power / voltage / session energy | `sensor` (power, voltage, energy devices) | Native device classes; Energy Dashboard eligible for the kWh sensor (`state_class=total_increasing`, `device_class=energy`). |
| Eco / safety / over-current / timer / power-outage / schedule-active | `binary_sensor` | Event-driven booleans reported by the firmware. |
| Timer duration (device type 3) | `number` | `manual/rx` carries `duration` in seconds; range 1 s – 4294967295 s but sensible UI range 5 s – 24 h. |
| Device type (1/2/3) | `select` | Enumerated firmware value (`deviceType` in `config/rx`). |
| Timezone | `select` | Firmware stores a signed integer UTC hour offset (EU DST applied by firmware); discrete choices, not a free-form number. |
| Wi-Fi signal | `sensor` (`signal_strength`) | `wifiRSSI` from `info/tx`. |
| Firmware version | `sensor` (diagnostic) | `firmwareVersion` from `info/tx`. |
| Availability | Coordinator-driven entity `available` | Keepalive every 30 s + a retained LWT as immediate offline signal. |

### Scheduling: delegated to Home Assistant

The firmware has its own schedule engine (fixed weekly slots written to
`schedules/{id}/rx`), but it is deliberately not exposed by this integration.
Automation lives in Home Assistant: native schedules and automations drive the
`switch` entity. If the firmware still has schedule slots configured from the
companion app, they keep running on the device — clear them in the app if all
scheduling is meant to live in Home Assistant.

## HACS / packaging decisions

* Repo layout `ha_integration/` mirrors the required HACS structure directly:
  `custom_components/my_switch/...`, root `hacs.json`, root `README.md`,
  `brand/my_switch/icon.png`. The folder can be used as the HACS repository root.
* Manifest includes all keys required by HACS and hassfest (`domain`, `name`,
  `version`, `documentation`, `issue_tracker`, `codeowners`, `config_flow`,
  `dependencies`, `iot_class`, `log_level`, `homeassistant-version`).
* No `requirements` in the manifest: the integration uses only the Python
  standard library and the built-in `mqtt` integration (quality-scale rule: no
  unnecessary dependencies).
