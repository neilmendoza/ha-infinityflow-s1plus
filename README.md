# ha-infinityflow-s1plus

Unofficial InfinityFlow S1+ monitor for Home Assistant. Reports filament input state (A/B) to Home Assistant over MQTT discovery, from an
AppDaemon app. Home Assistant automations decide what to do (e.g. pause a Klipper printer when both
inputs are empty); works with any printer HA can pause. Relies on undocumented FlowQ cloud endpoints. See [CREDITS.md](CREDITS.md).

Status: **Phase 0** (probing the FlowQ API). The AppDaemon app does not exist yet.

## Dev setup

```
pyenv virtualenv 3.13.17 infinityflow-venv   # matches the AppDaemon add-on's Python
pyenv local infinityflow-venv
pip install -r requirements-dev.txt
cp dev/.env.example dev/.env            # fill in FlowQ email/password (gitignored)
```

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
