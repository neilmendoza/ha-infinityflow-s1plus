# ha-infinityflow-s1plus

Unofficial InfinityFlow S1+ monitor for Home Assistant. Reports filament input state (A/B) to Home Assistant over MQTT discovery, from an
AppDaemon app. Home Assistant automations decide what to do (e.g. pause a Klipper printer when both
inputs are empty); works with any printer HA can pause. Relies on undocumented FlowQ cloud endpoints. See [CREDITS.md](CREDITS.md).

Status: **Phase 2** (AppDaemon app running on a laptop against a real broker). HA automations come in Phase 3.

## Dev setup

```
pyenv virtualenv 3.13.17 infinityflow-venv   # matches the AppDaemon add-on's Python
pyenv local infinityflow-venv
pip install -r requirements-dev.txt
cp dev/.env.example dev/.env            # fill in FlowQ email/password (gitignored)
```

## Layout

```
apps/infinityflow_s1plus/
  infinityflow_s1plus.py     the AppDaemon app: wires FlowQ to MQTT, heartbeat, availability
  infinityflow_flowq.py      async FlowQ client (aiohttp only): login, refresh, websocket, resync
  infinityflow_model.py      pure state tracker: FlowQ payloads -> per-device state + input events
  infinityflow_discovery.py  pure builders for Home Assistant MQTT device discovery
dev/probe.py                 Phase 0 capture tool
dev/sanitize.py              raw captures -> scrubbed test fixtures
dev/run-appdaemon.sh         run AppDaemon on the laptop (MQTT plugin only) with dev topics
dev/purge-dev.py             remove the dev devices from HA (clears their retained MQTT messages)
tests/                       pytest (model, discovery, fixture replay, client vs fake FlowQ)
```

Module names are prefixed because AppDaemon imports every app module as a top-level module.

## Tests

```
python -m pytest
python apps/infinityflow_s1plus/infinityflow_flowq.py --minutes 2   # live: prints state and events
```

## Install in Home Assistant (AppDaemon add-on)

Needs the AppDaemon add-on and an MQTT broker (e.g. the Mosquitto add-on) with a login for AppDaemon.
The add-on's files are under `addon_configs/a0d7b954_appdaemon/` (reach them with the Samba share,
Studio Code Server or File editor add-on). Snippets are in `deploy/`.

1. Copy the `apps/infinityflow_s1plus/` folder (the four `.py` files) into the add-on's `apps/` folder.
2. Add the MQTT plugin block from `deploy/appdaemon.yaml.snippet` to `appdaemon.yaml`.
3. Add the keys from `deploy/secrets.yaml.example` to `secrets.yaml` with real values.
4. Add the entry from `deploy/apps.yaml.example` to `apps/apps.yaml`.
5. Restart the AppDaemon add-on. Its log should show `Connected to MQTT broker` and `Monitor status: online`.

HA then shows one device per S1+ (named after its FlowQ name) plus "InfinityFlow monitor". Rename them and
set their area in HA; your names are kept.

Entities per S1+:
- Input A/B: `active` / `loaded` / `sleep` / `unloaded` / `unknown`. Unavailable while the S1+ is offline.
- Input A/B event: `empty`, `loaded`, `active`, `sleep`, `unknown`, with `from`/`to` attributes.
- Input A/B remaining (estimate): disabled by default.
- Online, plus a diagnostic Last update sensor.

The monitor's "FlowQ connected" goes off or unavailable if the app loses FlowQ for more than 30 s,
stops, or stops sending its heartbeat.

## Laptop AppDaemon (development)

Needs `MQTT_HOST`, `MQTT_PORT`, `MQTT_USERNAME`, `MQTT_PASSWORD` in `dev/.env` (see `dev/.env.example`).

```
dev/run-appdaemon.sh          # Ctrl+C to stop
python dev/purge-dev.py       # afterwards: remove the dev devices from HA (--dry-run to preview)
```

It uses client id `appdaemon_dev_laptop`, topic prefix and node id `infinityflow_s1plus_dev`, so the dev
devices never collide with a production install.

## FlowQ protocol notes (observed 2026-12, S1+ firmware v2.0.1)

- Websocket frames (`action: update`):
  - `State`: `patch[0].state` = input A (left), `patch[1].state` = input B (right).
  - `FilamentSession`: `patch.s1plus_id`, `patch.position` (0 = A, 1 = B), `patch.percent`. Sometimes sent twice.
  - `S1Plus`: `patch.online`, `updating`, `firmware_version`, `marked_for_udpate` (sic).
- Input states: `active`, `loaded`, `sleep`, `unloaded`. `active` flickers while loading or pulling filament and
  during boot. Reloading goes straight from `unloaded` to `active`.
- The socket is silent when idle and never answers `{"type": "ping"}`. The server closes it every 300 s
  ("Connection timeout"); reconnecting and resyncing over REST is normal.
- While an S1+ is offline, FlowQ keeps reporting its last input states.
- Percent is FlowQ's estimate from roll size and usage, not a measurement.
- Access tokens last 1 h; an expired one gets HTTP 498.

## Phase 0: probe

`dev/probe.py` records raw FlowQ traffic to `dev/captures/*.jsonl` (gitignored: raw frames may
contain account details; tokens and passwords are never written).

```
python dev/probe.py devices                          # list S1+ devices, ids and fields
python dev/probe.py capture --label <scenario>       # record until Ctrl+C
```

While capturing, type a note and press Enter to timestamp what you are doing ("pulling A now").

Scenarios to capture:

| Label | What to do | Answers |
|---|---|---|
| `baseline` | `--minutes 2`, touch nothing | message types at rest, pongs? |
| `run-a-empty` | run (or pull) A until empty while B loaded | A/B order, events on empty |
| `switch-to-b` | let the S1+ auto-switch to B | `active` transitions |
| `reload-a` | load A again | unloaded → loaded sequence |
| `both-empty` | both inputs unloaded | the pause condition |
| `power-cycle` | power the S1+ off, wait 1 min, on | `online` in REST, WS frames? |
| `s1-network-off` | disconnect the S1+ from Wi-Fi/network | how offline shows up |
| `refresh-test` | `--refresh-after 60 --minutes 4` | token refresh + reconnect works |
| `no-refresh` | `--no-refresh --minutes 75` | does the WS/REST die when the token expires? |
| `two-sessions` | two `capture` runs in two terminals at once | do sessions kick each other? |
