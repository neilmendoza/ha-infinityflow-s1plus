# ha-infinityflow-s1plus

Unofficial Home Assistant integration for the InfinityFlow S1+ filament
feeder. An AppDaemon app reads each S1+'s input A/B state from the FlowQ cloud and publishes it to Home
Assistant over MQTT discovery. A blueprint then pauses your printer when both inputs run empty.

- One HA device per S1+ on your FlowQ account, with live input states and events.
- Home Assistant notices when monitoring stops working (S1+ offline, FlowQ unreachable, AppDaemon down).
- The included blueprint pauses a Klipper printer through the Moonraker integration. The entities work
  with any printer HA can pause.

> **Unofficial.** This relies on undocumented FlowQ cloud endpoints that may change without notice, and
> on your internet connection. Treat it as an extra safety net, not a replacement for the printer's own
> filament runout sensor. Not affiliated with InfinityFlow.

## Requirements

- Home Assistant with the **AppDaemon** add-on (tested with 4.5.13).
- An MQTT broker, e.g. the **Mosquitto** add-on, with the MQTT integration set up in HA and a broker
  login for AppDaemon (in the Mosquitto add-on's configuration, under Logins).
- Your FlowQ account email and password.
- For the blueprint: the [Moonraker integration](https://github.com/marcolivierarsenault/moonraker-home-assistant)
  and the Home Assistant companion app for notifications.

## Install

### 1. The AppDaemon app

The add-on's files are in `addon_configs/a0d7b954_appdaemon/`. You can reach them with the Samba share,
Studio Code Server or the File editor add-on.

1. Copy the `apps/infinityflow_s1plus/` folder (four `.py` files) into the add-on's `apps/` folder.
2. In `appdaemon.yaml`, add an MQTT plugin next to the existing HASS plugin
   (from [`deploy/appdaemon.yaml.snippet`](deploy/appdaemon.yaml.snippet)):
   ```yaml
   appdaemon:
     plugins:
       MQTT:
         type: mqtt
         namespace: mqtt
         client_host: core-mosquitto
         client_port: 1883
         client_user: !secret mqtt_username
         client_password: !secret mqtt_password
         client_id: appdaemon           # its will topic is appdaemon/status
         client_topics: NONE            # don't subscribe to every topic
   ```
3. In `secrets.yaml` (next to `appdaemon.yaml`), add your logins:
   ```yaml
   flowq_email: you@example.com
   flowq_password: your-flowq-password
   mqtt_username: appdaemon-mqtt
   mqtt_password: your-mqtt-password
   ```
4. In `apps/apps.yaml`, add the app:
   ```yaml
   infinityflow_s1plus:
     module: infinityflow_s1plus
     class: InfinityFlowS1Plus
     flowq_email: !secret flowq_email
     flowq_password: !secret flowq_password
     devices: all                   # or a list of FlowQ S1+ ids
     mqtt_namespace: mqtt
     lwt_topic: appdaemon/status    # <client_id>/status from step 2
   ```
5. Restart the AppDaemon add-on. Its log should show `Connected to MQTT broker` and `Monitor status: online`.

### 2. Devices in Home Assistant

HA now shows one device per S1+, named after its FlowQ name, plus an **InfinityFlow monitor** device.
Rename them and set their areas as you like; your names are kept. Do this before building automations,
so the entity IDs don't change under them.

| Entity | What it shows |
|---|---|
| Input A / Input B | `active`, `loaded`, `sleep`, `unloaded` (empty) or `unknown`. Unavailable while the S1+ is offline or monitoring is down. |
| Input A / B event | Fires `empty`, `loaded`, `active`, `sleep` on each change, with `from` / `to` attributes. Shows in the logbook. |
| Online | Whether the S1+ is connected to FlowQ. |
| Input A / B remaining (estimate) | FlowQ's estimate from roll size and usage, not a measurement. Disabled by default. |
| Last update | Diagnostic: time of the last change, with FlowQ's raw device data as attributes. |
| FlowQ connected (monitor) | Off or unavailable if the app loses FlowQ for over 30 s, stops, or stalls. |

### 3. Printer guard blueprint

For each S1+ that feeds a printer, while that printer is printing, the blueprint:
- presses **Pause Print** when both inputs stay empty for 5 s, and sends a notification with a **Resume** button;
- notifies when one input runs empty (the S1+ switches to the other one);
- notifies when monitoring is lost for 2 min, or HA loses contact with the printer.

1. In the Moonraker integration, enable **Current Print State**, **Pause Print** and **Resume Print**.
2. Go to Settings → Automations & scenes → Blueprints → **Import blueprint**, and paste:
   ```
   https://github.com/neilmendoza/ha-infinityflow-s1plus/blob/main/examples/home-assistant/blueprints/automation/s1plus_printer_guard.yaml
   ```
3. Open **InfinityFlow S1+ printer guard** → **Create automation**. Pick the S1+'s Input A and B, the
   monitor's FlowQ connected, the printer's three entities and your phone. Create one automation per printer.

Later, the blueprint's ⋮ menu → **Re-import blueprint** pulls updates.

**Test it on an idle printer:** in Developer tools → States, set one input sensor to `unloaded` (and the
other too, if it isn't already). The automation's trace should show it triggered, then stopped because the
printer isn't printing. Set the sensors back to their real values afterwards: a faked state stays until the
S1+ next reports a change. Then repeat during a short print: it should pause and notify you.

**Check what your printer's `PAUSE` does.** The blueprint uses the printer's own `PAUSE` and `RESUME`
macros. Make sure `PAUSE` keeps the bed heated during a long wait; Klipper's idle timeout turns all heaters
off after 10 min by default. The stock Elegoo OrangeStorm Giga config is fine: the bed stays on and only
the hotend drops to 140 °C after 30 min. Otherwise, see the emergency pause macros in the
[upstream project](https://github.com/pietou-projects/infinity-flow-s1plus-klipper-watcher). Stock
`PAUSE` macros usually don't check that a print is running, which is why the blueprint does.

## Limitations

- **Cloud-dependent.** If FlowQ or your internet is down, nothing can pause the printer. You get the
  "monitoring lost" notification instead.
- **Two red lights.** The S1+ "general device error" doesn't show up in FlowQ's data, so it can't be
  detected (found by upstream; reported to InfinityFlow).
- **Up to a few seconds of delay** between the S1+ and Home Assistant, plus the 5 s both-empty delay.

## How it works

```
S1+ → FlowQ cloud → (REST + websocket) → AppDaemon app → MQTT → Home Assistant → automation → Moonraker
```

The app logs in to FlowQ, keeps a websocket open for live changes and polls the REST device list every
60 s to catch anything missed. FlowQ closes the websocket every 5 minutes; the app reconnects at once and
resyncs, and only reports itself offline if it stays disconnected for over 30 s. Events fire only on real
changes, so a reconnect never produces a false "empty".

Every S1+ entity becomes unavailable if AppDaemon dies (MQTT last will), if the app reports FlowQ offline,
or, for the inputs, if the S1+ itself is offline. FlowQ keeps reporting an offline S1+'s last states, and
those must not drive automations. A heartbeat every 30 s makes "FlowQ connected" go unavailable if the app
stalls.

### FlowQ protocol notes (observed 2026-12, S1+ firmware v2.0.1)

- REST: `/v1/identity/login`, `/v1/identity/token/refresh`, `/v1/identity/ws/token`, `/v1/s1plus/devices`
  on `https://api.infinityflow3d.com/api`. Websocket: `wss://ws.infinityflow3d.com/ws?token=…`.
- Websocket frames (`action: update`):
  - `State`: `patch[0].state` = input A (left), `patch[1].state` = input B (right).
  - `FilamentSession`: `patch.s1plus_id`, `patch.position` (0 = A, 1 = B), `patch.percent`. Sometimes sent twice.
  - `S1Plus`: `patch.online`, `updating`, `firmware_version`, `marked_for_udpate` (sic).
- `active` flickers while filament is loaded or pulled, and during boot. A reload goes straight from
  `unloaded` to `active`.
- The socket is silent when idle and never answers `{"type": "ping"}`. The server closes it every 300 s.
- Access tokens last 1 h; an expired one gets HTTP 498. Two logins on one account coexist.

## Development

```
pyenv virtualenv 3.13.17 infinityflow-venv   # the AppDaemon add-on's Python
pyenv local infinityflow-venv
pip install -r requirements-dev.txt
cp dev/.env.example dev/.env                 # FlowQ and MQTT logins (gitignored)

python -m pytest
python apps/infinityflow_s1plus/infinityflow_flowq.py --minutes 2   # live FlowQ check, prints changes
dev/run-appdaemon.sh                         # full app on the laptop against your broker; Ctrl+C to stop
python dev/purge-dev.py                      # then remove the dev devices from HA (--dry-run to preview)
```

The laptop run uses topic prefix and node id `infinityflow_s1plus_dev`, so its devices never collide with
the add-on's.

```
apps/infinityflow_s1plus/
  infinityflow_s1plus.py     the AppDaemon app: FlowQ to MQTT, heartbeat, availability
  infinityflow_flowq.py      async FlowQ client (aiohttp only): login, refresh, websocket, resync
  infinityflow_model.py      pure state tracker: FlowQ payloads to per-device state and events
  infinityflow_discovery.py  pure builders for HA MQTT discovery payloads
examples/home-assistant/     the printer guard blueprint
deploy/                      config snippets for the AppDaemon add-on
dev/                         laptop tools: probe (raw FlowQ capture), sanitize, AppDaemon run, purge
tests/                       pytest: model, discovery, replay of scrubbed captures, client vs fake FlowQ
```

Module names are prefixed because AppDaemon imports every app module as a top-level module.
`dev/probe.py` records raw FlowQ traffic to `dev/captures/` (gitignored); `dev/sanitize.py` scrubs
captures into `tests/fixtures/`.

## Credits and license

MIT. Based on [infinity-flow-s1plus-klipper-watcher](https://github.com/pietou-projects/infinity-flow-s1plus-klipper-watcher)
by Team Factory (MIT), which worked out the FlowQ endpoints and the S1+ state mapping. See
[CREDITS.md](CREDITS.md) and [LICENSE](LICENSE).
