# MySwitch MQTT Protocol Reference

Complete reference of the wire protocol, reverse-engineered from
`mySwitchV2_IDF/main/` (firmware 26.6) and corroborated by the production cloud
backends and `bootlog from production.txt`. **This document is the single source of
truth for topic names, payload fields, units, and semantics used by the HA
integration.** No topic or field in the integration exists that is not listed here.

## 1. Broker, client, session

| Property | Value (firmware default) | Source |
|---|---|---|
| Broker | `mqtt.myswitch.gr`, port `8883`, TLS (`mqtts://.../{urlPath}` with `urlPath=mqtt`) | `global.cpp:366` |
| Username | `my_switch_kh` (shared for all devices) | `global.cpp:369` |
| Password | `my_switch_khmy_switch_kh` (shared, same on every device) | `global.cpp:370` |
| Client id | the device **serial** (= 12-char uppercase hex Wi-Fi MAC) | `mqtt.cpp` (`.client_id = myswitch_info.serialNumber`) |
| Protocol | MQTT v5 | `mqtt.cpp` (`MQTT_PROTOCOL_V_5`) |
| Publish QoS | **1** (`mqttQos = 1`) | `global.cpp:258` |
| MQTT client keepalive | **10 s** (protocol-level PINGREQ) | `global.cpp:260` |
| Clean session | **false** → persistent sessions | `global.cpp:261` (`mqttCleanSession=false`) → `disable_clean_session = !mqttCleanSession` in `mqtt.cpp` |
| Application keepalive | JSON publish **every 30 s** on `.../keepalive` | `global.cpp:538` (`myswitch_keepalive.interval = 30000`) |
| LWT | retained, QoS 1 (boot-diagnostics JSON) | `mqtt.cpp` (`.session.last_will`) |
| Connect properties | `session_expiry_interval=0`, `will_delay_interval=10`, `message_expiry_interval=10` | `mqtt.cpp` `set_connect_property()` |

> HA implications:
> * The HA-side broker must accept this shared username/password (or the user
>   re-points the device via its `:80` web page — the only way to change
>   credentials; `config/rx` does **not** carry username/password).
> * QoS 1 + persistent session means **QoS-1 message redelivery is possible**
>   after HA or the broker restarts. The integration therefore treats
>   `manual/rx` as idempotent-safe (single toggle pulse, state re-synchronized
>   from `status/tx`/`manual/tx` after every command) and documents the hazard.

## 2. Topic map

Base topic: `my_switch_kh/{SERIAL}` where `{SERIAL}` is the WiFi MAC without
colons, uppercase hex, 12 chars (e.g. `24EC4AE20FEC`).

| Topic (relative to base) | Dir | QoS / Retain | When published / subscribed |
|---|---|---|---|
| `info/tx` | device→broker | QoS1, **retain true**, once per MQTT connect | `mqtt.cpp:751` |
| `status/tx` | device→broker | QoS1, not retained, **event-driven** (see §4.1) | `mqtt.cpp:785` |
| `manual/tx` | device→broker | QoS1, not retained, echo after every manual action | `mqtt.cpp:674` |
| `manual/rx` | broker→device | subscribed; **toggle command** | `mqtt.cpp:571` |
| `config/rx` | broker→device | subscribed; **full config, missing keys reset the device** | `mqtt.cpp:561`, applied by `config/device_cfg.cpp load_config()` |
| `keepalive` | device→broker | QoS1, not retained, every 30 s | `mqtt.cpp:817` |

The firmware additionally defines topics that only the cloud backends, the
companion app, or the debug task use (`info/rx`, `status/rx`, `config/tx`,
`schedules/{id}/rx`, `schedules/{id}/tx`, `ota/rx`, `create/tx`, `create/rx`,
`stats/tx`, `my_switch_kh/debug/{SERIAL}/tx`). The HA integration neither
subscribes to nor publishes on them, so they are not documented further here.

## 3. Payload schemas (device → broker)

All payloads are JSON objects (ArduinoJson, `serializeJsonPretty`, hence
whitespace is present and **parsers must not assume compact JSON**).

### 3.1 `info/tx` (retained, once per connect)

```json
{
  "firmwareVersion": "26.6",
  "macAddress": "24EC4AE20FEC",
  "wifiRSSI": -63,
  "wifiSSID": "...": 100
}
```

* `firmwareVersion` — string, `FW_VERSION`.
* `macAddress` — the serial, 12-char uppercase hex.
* `wifiRSSI` — integer, dBm.
* `wifiSSID` — string.

### 3.2 `status/tx` (event-driven)

```json
{
  "boot": false,
  "eco": false,
  "outputStatus": false,
  "safety": false,
  "timer": false,
  "overCurrent": false,
  "currentPowerConsumption": 0.0,
  "lineVoltage": 231.4,
  "lastPowerConsumption": 0.123,
  "powerOutage": false,
  "schedule": false
}
```

| Field | Type | Unit / semantics |
|---|---|---|
| `boot` | bool | `true` only on the first connect-time publish. |
| `eco` | bool | Eco mode latched (water heater, current < 5 A for 10 s → off). |
| `outputStatus` | bool | Relay (load) state — the authoritative ON/OFF. |
| `safety` | bool | Safety auto-off latched (continuous-heating timeout reached). |
| `timer` | bool | Set `true` when a manual countdown expired and turned the load off; cleared by the next ON. |
| `overCurrent` | bool | Over-current trip latched (current above the configured threshold). |
| `currentPowerConsumption` | float | **kW** (`pwr_monitor_status.power / 1000.0`, power in W). |
| `lineVoltage` | float | volts (RMS). |
| `lastPowerConsumption` | float | **kWh, cumulative for the current session** (accumulator in Wh, `+= W·ms/360e6` while relay on; `/1000.0` when published; reset to 0 on every ON). Name on the wire is "last…", semantics are *this session total*. |
| `powerOutage` | bool | Always `false` in firmware 26.6 (set only in the ON-reset path). Exposed as a diagnostic binary sensor. |
| `schedule` | bool | `true` while a schedule is driving the output (from `myswitch_status.schedule`). |

`status/tx` publish triggers (from `my_switch.cpp`, `eco.cpp`, `safety.cpp`,
`safety`/pwr monitor, `schedule.cpp`, `mqtt.cpp`): connect, manual ON/OFF (app or
button), timer expiry OFF, eco trip, safety trip, over-current trip, schedule
start/stop, power delta **> 300 W in 30 s** while relay on. **No cadence at
steady state.**

### 3.3 `manual/tx` (echo after every manual action, app or button)

```json
{ "manual": true, "timer": 1, "duration": 900, "timestamp": 1763000000 }
```

* `manual` — the latched manual flag as it was consumed (always `true` here).
* `timer` — 0/1, whether timed mode was set from the last command.
* `duration` — **seconds** (uint32).
* `timestamp` — `outputEnabledTimestamp` (epoch seconds) or 0.

### 3.4 `keepalive` (every 30 s)

```json
{ "keepAlive": true, "timestamp": 1763000000 }
```

The only steady-state traffic; the availability contract.

## 4. Payload schemas (broker → device)

### 4.1 `config/rx` — full configuration. **CRITICAL: before firmware 26.7,
any missing key resets that field to firmware default** (ArduinoJson null →
`0`/`false`/`""`). A writer must always send the complete object.

**Since 26.7** the broker pair is protected: a missing or empty
`mqttServer` and a missing or zero `mqttPort` leave the stored values
untouched (a zeroed port is recovered to the factory default on next boot),
so a partial document can no longer orphan the device from its broker.

```json
{
  "name": "Boiler",
  "debug": false,
  "schedulesEnabled": true,
  "notificationsEnabled": true,
  "timezone": 2,
  "deviceType": 2,
  "deviceCreated": true,
  "timerTimeout": 15,
  "mqttServer": "ha.local",
  "mqttPort": 1883,
  "debugTask": false,
  "debugRAM": false
}
```

| Field | Type | Notes |
|---|---|---|
| `name` | string | `char name[64]` NVS. |
| `debug` | bool | Log verbosity. |
| `schedulesEnabled` | bool | Master switch for the schedule engine. |
| `notificationsEnabled` | bool | Cloud push flag (in HA it is informational). |
| `timezone` | int | Signed UTC whole-hour offset; EU summer-time is **applied by the firmware itself** (adds +1 h during DST). Range used by app: -11..12. |
| `deviceType` | int | `1` = Other, `2` = WaterHeater, `3` = Timer. Type 2 starts the eco+safety tasks; any other value stops them. |
| `deviceCreated` | bool | "Provisioned by cloud" flag. |
| `timerTimeout` | int minutes | Default countdown for manual ON without explicit duration (default 15). |
| `mqttServer` | string | Broker host. Takes effect on next MQTT client (re)init / reboot — HA republishes and may need a device reboot. **Since 26.7:** missing/empty = keep stored value. |
| `mqttPort` | int | Same note. **Since 26.7:** missing/zero = keep stored value. |
| `debugTask` / `debugRAM` | bool | Debug toggles. |

Username/password are **not** part of `config/rx`. The production egress keeps
this topic **retained** so the device converges on last config at every
connect; the HA integration does the same (single source of truth per device).

The integration's own `config/rx` payload names the broker the device must
dial, resolved in this order: (1) the broker host stored at pairing time
(`entry.data`), (2) the `device_broker_host` option, (3) the MQTT
integration's own broker host — unless that is a single-label internal name
(e.g. the HAOS *Mosquitto broker* add-on's `core-mosquitto`, which only
resolves inside Docker), in which case the machine's LAN IP is used instead.
When a resolvable host cannot be determined, the `mqttServer`/`mqttPort`
pair is **omitted** from the document entirely (firmware 26.7+ treats a
missing pair as "keep the stored value"; on 26.6 a missing port zeroes it,
which self-heals on the next valid document). The port is **1883**
(preferred; the MQTT entry's own port is used when that is 8883 or another
explicit non-standard value). Legacy pre-1.2.0 entries that rely on the
derived fallback surface a Repairs notification whose fix flow stores an
explicit `device_broker_host` and re-publishes immediately (see README,
Options).

### 4.2 `manual/rx` — TOGGLE command

```json
{ "manual": true, "timer": 1, "duration": 300 }
```

* The device reacts **only when `manual == true`** (`if (manualDoc["manual"] ==
  true)`), a `manual:false` payload is ignored. Every `manual:true` **toggles the
  relay** (drives `io_cfg.relay` one-shot, which inverts the physical relay —
  `io.cpp:148..189`). There is **no absolute ON/OFF command** on the wire.
* `timer` (0/1) + `duration` (**seconds**, uint32) are always applied from the
  same message (missing → 0) and persisted to NVS. When relay was OFF, a
  `timer:1, duration>0` message starts a countdown that auto-OFFs after
  `duration` seconds (enforced in `my_switch.cpp` via
  `ntp_cfg.now - outputEnabledTimestamp > duration`). The integration
  always sends `timer:0, duration:0`, so no countdown is ever armed from
  HA — only the mobile app can start one.
* Consequences for HA: it must know the current `outputStatus` before commanding
  (it does — mirrored from `status/tx`/`manual/tx`), and a duplicate/delayed
  `manual:true` (QoS1 redelivery) will invert the state again. HA mitigates by
  re-reading state on the next `status/tx` and by sending at most one toggle
  per user intent.
* The relay engage profile is 100 % duty for 5 s then 50 % hold; drop is
  immediate → expect a click and ~5 s of full coil current on every ON.

## 5. HA command → topic mapping (implemented by the integration)

| HA action | Topic | Payload |
|---|---|---|
| Switch ON/OFF (any type) | `manual/rx` | `{"manual": true, "timer": 0, "duration": 0}` — the device-side countdown is deliberately never armed (scheduling is Home Assistant's job), so the relay stays on until HA toggles it off. |
| Rename device / device type / timezone / toggles | `config/rx` | **full 15-key object** (retained) |
| Point device at HA broker | `config/rx` | `mqttServer` + `mqttPort` (device must re-init MQTT / reboot) |

## 6. Quirks & hazards register (all firmware-verified)

1. **Toggle semantics** — `manual/rx` inverts state; absolute control needs a
   prior read (§4.2).
2. **No absolute OFF** — no other off-path exists over MQTT; eco/safety/schedule
   can also turn the load off on their own.
3. **Missing config keys reset fields** (§4.1) — always publish the full config.
4. **No periodic status** — `status/tx` is event-driven; availability must come
   from keepalive (30 s) + LWT.
5. **`lastPowerConsumption` = kWh of the current session** (Wh accumulator /
   1000), reset on every ON — not "kWh of last session", not a rate.
6. **The LWT is retained** — first retained LWT payload seen = offline; it is
   refreshed at every reconnect (new boot diagnostics), so it stays "stale"
   while the device is up.
7. **QoS1 + persistent session** — duplicate redelivery of `manual/rx` possible
   across reboots of HA or the broker; HA handles by re-syncing from
   `status/tx`/`manual/tx` and never re-sending a command it hasn't confirmed.
8. **Broker credentials shared & only changeable via the `:80` web UI** — the
   HA broker must accept `my_switch_kh`/`my_switch_khmy_switch_kh`.
9. **`mqttServer`/`mqttPort` in `config/rx` are delayed** — applied at next
   client (re)initialization (i.e. after reboot).
10. **`powerOutage` always false** in 26.6 — exposed for completeness, labeled
    diagnostic.
11. **Timezone is an integer UTC hour** with EU DST auto-applied by the
    firmware — a device set to `1` runs on `2` during CEST.
12. **`duration` is seconds** in `manual/rx`/`manual/tx`; the *timer* entity in
    the app UI is minutes at the app level but the wire is seconds — HA uses
    seconds directly (number, 1 s..86400 s).
13. **Retained `info/tx` and `config/rx`** — the integration subscribes to both
    at setup to seed its state before any live traffic.
14. **ArduinoJson pretty JSON** — whitespace present; parse leniently.
15. **Serial = MAC** — 12-char hex, case-normalized to uppercase by HA on entry.
