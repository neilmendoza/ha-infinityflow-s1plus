"""Pure S1+ state model: FlowQ REST/websocket payloads in, per-device state and input events out.

No IO and no AppDaemon imports, so it can be unit tested and replayed against captures.

FlowQ message shapes (observed 2026-12, S1+ firmware v2.0.1; see README "FlowQ protocol notes"):
  REST /v1/s1plus/devices       list of devices: id, name, state_a/b, state_a/b_percent, online, ...
  WS  resource=State            patch = [{"state": A}, {"state": B}]   (patch[0] = A = left)
  WS  resource=FilamentSession  patch = {"s1plus_id", "position" (0 = A, 1 = B), "percent"}
  WS  resource=S1Plus           patch = {"online", "updating", "firmware_version", "marked_for_udpate"}
The A/B mapping comes from pietou-projects/infinity-flow-s1plus-klipper-watcher (MIT).
"""

from dataclasses import dataclass, field

INPUTS = ("a", "b")
INPUT_STATES = ("active", "loaded", "sleep", "unloaded")
UNKNOWN = "unknown"
SENSOR_STATES = INPUT_STATES + (UNKNOWN,)
EVENT_TYPES = ("empty", "loaded", "active", "sleep", UNKNOWN)


def normalize_state(raw):
    """Map a FlowQ input state to one of SENSOR_STATES (None stays None: not known yet)."""
    result = None
    if raw is not None: result = raw if raw in INPUT_STATES else UNKNOWN
    return result


def event_type_for(old, new):
    """Event type for an input changing from old to new.

    "empty" when filament runs out or is pulled, "loaded" when it comes back from empty
    (FlowQ goes straight from unloaded to active on a reload, so "loaded" can't be the
    new state name). Otherwise the new state's name.
    """
    if new == "unloaded": result = "empty"
    elif old == "unloaded": result = "loaded"
    elif new in INPUT_STATES: result = new
    else: result = UNKNOWN
    return result


@dataclass
class InputEvent:
    device_id: str
    input: str
    event_type: str
    from_state: str
    to_state: str

    def payload(self):
        """Payload for an HA MQTT event entity: event_type plus attributes."""
        return {"event_type": self.event_type, "from": self.from_state, "to": self.to_state}


@dataclass
class DeviceState:
    device_id: str
    name: str = None
    input_a: str = None
    input_b: str = None
    raw_a: str = None
    raw_b: str = None
    percent_a: float = None
    percent_b: float = None
    online: bool = None
    firmware_version: str = None
    updating: bool = None
    update_available: bool = None
    last_update: str = None
    rest: dict = field(default_factory=dict)

    def seeded(self):
        return self.input_a is not None and self.input_b is not None

    def state_payload(self):
        """Retained JSON on <prefix>/<device id>/state; the HA entities read it via value_template."""
        return {
            "input_a": self.input_a,
            "input_b": self.input_b,
            "input_a_percent": self.percent_a,
            "input_b_percent": self.percent_b,
            "online": bool(self.online),
            "last_update": self.last_update,
        }

    def attributes_payload(self):
        """Diagnostic attributes: raw states and the latest REST record, minus account identifiers."""
        rest = {k: v for k, v in self.rest.items() if k not in ("owner", "group", "mac_address", "id")}
        return {
            "raw_state_a": self.raw_a,
            "raw_state_b": self.raw_b,
            "firmware_version": self.firmware_version,
            "updating": self.updating,
            "update_available": self.update_available,
            "flowq": rest,
        }


@dataclass
class ApplyResult:
    events: list = field(default_factory=list)
    changed: set = field(default_factory=set)
    new_devices: set = field(default_factory=set)

    def merge(self, other):
        self.events.extend(other.events)
        self.changed |= other.changed
        self.new_devices |= other.new_devices


class Tracker:
    """Keeps the last-known state of each S1+ and turns FlowQ payloads into events.

    device_ids: the ids to track, or None for every device on the account.
    The first value seen for an input only seeds it; events fire on real transitions only,
    so a resync after a reconnect that finds the same state emits nothing.
    """

    def __init__(self, device_ids=None):
        self.device_ids = set(device_ids) if device_ids else None
        self.devices = {}

    def tracks(self, device_id):
        return device_id is not None and (self.device_ids is None or device_id in self.device_ids)

    def _device(self, device_id, result):
        device = self.devices.get(device_id)
        if device is None:
            device = DeviceState(device_id)
            self.devices[device_id] = device
            result.new_devices.add(device_id)
        return device

    def _set_input(self, device, which, raw, result):
        old = getattr(device, "input_" + which)
        new = normalize_state(raw)
        setattr(device, "raw_" + which, raw)
        if new is not None and new != old:
            setattr(device, "input_" + which, new)
            result.changed.add(device.device_id)
            if old is not None: result.events.append(InputEvent(device.device_id, which, event_type_for(old, new), old, new))

    def _set_field(self, device, name, value, result):
        if value is not None and getattr(device, name) != value:
            setattr(device, name, value)
            result.changed.add(device.device_id)

    def _stamp(self, result, now):
        for device_id in result.changed: self.devices[device_id].last_update = now

    def apply_rest(self, payload, now=None):
        """Apply a /v1/s1plus/devices response (list, or {"devices": [...]})."""
        result = ApplyResult()
        devices = payload if isinstance(payload, list) else (payload or {}).get("devices", [])
        for record in devices:
            device_id = record.get("id") if isinstance(record, dict) else None
            if self.tracks(device_id):
                device = self._device(device_id, result)
                device.rest = record
                self._set_field(device, "name", record.get("name"), result)
                self._set_input(device, "a", record.get("state_a"), result)
                self._set_input(device, "b", record.get("state_b"), result)
                self._set_field(device, "percent_a", record.get("state_a_percent"), result)
                self._set_field(device, "percent_b", record.get("state_b_percent"), result)
                self._set_field(device, "online", record.get("online"), result)
                self._set_field(device, "firmware_version", record.get("firmware_version"), result)
                self._set_field(device, "updating", record.get("updating"), result)
                self._set_field(device, "update_available", record.get("update_available"), result)
        self._stamp(result, now)
        return result

    def apply_message(self, message, now=None):
        """Apply one decoded websocket frame. Unknown or malformed frames are ignored."""
        result = ApplyResult()
        if isinstance(message, dict) and message.get("action") == "update":
            resource = message.get("resource")
            patch = message.get("patch")
            if resource == "State": self._apply_state(message.get("id"), patch, result)
            elif resource == "FilamentSession": self._apply_filament(patch, result)
            elif resource == "S1Plus": self._apply_s1plus(message.get("id"), patch, result)
        self._stamp(result, now)
        return result

    def _apply_state(self, device_id, patch, result):
        valid = isinstance(patch, list) and len(patch) >= 2 and all(isinstance(p, dict) for p in patch[:2])
        if valid and self.tracks(device_id):
            device = self._device(device_id, result)
            self._set_input(device, "a", patch[0].get("state"), result)
            self._set_input(device, "b", patch[1].get("state"), result)

    def _apply_filament(self, patch, result):
        if isinstance(patch, dict) and self.tracks(patch.get("s1plus_id")) and patch.get("position") in (0, 1):
            device = self._device(patch["s1plus_id"], result)
            name = "percent_a" if patch["position"] == 0 else "percent_b"
            self._set_field(device, name, patch.get("percent"), result)

    def _apply_s1plus(self, device_id, patch, result):
        if isinstance(patch, dict) and self.tracks(device_id):
            device = self._device(device_id, result)
            self._set_field(device, "online", patch.get("online"), result)
            self._set_field(device, "updating", patch.get("updating"), result)
            self._set_field(device, "firmware_version", patch.get("firmware_version"), result)


class LinkStatus:
    """Is the FlowQ link "online" for HA's purposes?

    FlowQ closes the websocket every 300 s and we reconnect within ~1-2 s. Reporting each
    of those as an outage would flap every entity to unavailable, so a disconnect only
    counts once it lasts longer than grace seconds. Times are monotonic seconds.
    """

    def __init__(self, grace=30.0):
        self.grace = grace
        self.connected = False
        self.ever_connected = False
        self.down_since = None

    def up(self, now):
        self.connected = True
        self.ever_connected = True
        self.down_since = None

    def down(self, now):
        if self.connected or self.down_since is None: self.down_since = now
        self.connected = False

    def online(self, now):
        in_grace = self.ever_connected and self.down_since is not None and now - self.down_since < self.grace
        return self.connected or in_grace
