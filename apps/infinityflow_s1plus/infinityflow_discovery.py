"""Pure builders for Home Assistant MQTT device discovery payloads and topic names.

Uses HA's device-based discovery (one retained config per device under
<discovery_prefix>/device/<object_id>/config, with all entities in "cmps"), so a device is
created, updated or removed with a single message.

Topics (prefix = topic_prefix, default "infinityflow_s1plus"):
  <prefix>/status                 "online"/"offline", retained; republished as a heartbeat
  <prefix>/<device id>/state      JSON from DeviceState.state_payload(), retained
  <prefix>/<device id>/attributes JSON from DeviceState.attributes_payload(), retained
  <prefix>/<device id>/input_a/event, .../input_b/event   event entity payloads, not retained
"""

from infinityflow_model import EVENT_TYPES, SENSOR_STATES

VERSION = "0.1.0"
ORIGIN = {"name": "ha-infinityflow-s1plus", "sw": VERSION}
HEARTBEAT_EXPIRE_AFTER = 90


def status_topic(prefix):
    return "{}/status".format(prefix)


def state_topic(prefix, device_id):
    return "{}/{}/state".format(prefix, device_id)


def attributes_topic(prefix, device_id):
    return "{}/{}/attributes".format(prefix, device_id)


def event_topic(prefix, device_id, which):
    return "{}/{}/input_{}/event".format(prefix, device_id, which)


def device_config_topic(discovery_prefix, node_id, device_id):
    return "{}/device/{}_{}/config".format(discovery_prefix, node_id, device_id)


def monitor_config_topic(discovery_prefix, node_id):
    return "{}/device/{}_monitor/config".format(discovery_prefix, node_id)


def _app_availability(prefix, lwt_topic):
    """Available while our app says online and (if known) AppDaemon's MQTT client is alive."""
    availability = [{"topic": status_topic(prefix)}]
    if lwt_topic: availability.append({"topic": lwt_topic})
    return availability


def device_config(prefix, discovery_prefix, node_id, device_id, name=None, firmware=None, lwt_topic=None):
    """(topic, payload) creating one HA device for an S1+ with all its entities."""
    uid = "{}_{}".format(node_id, device_id)
    state = state_topic(prefix, device_id)
    app_availability = _app_availability(prefix, lwt_topic)
    # Input entities also go unavailable while the S1+ itself is offline: FlowQ keeps
    # reporting its last states then, and those must not drive automations.
    input_availability = app_availability + [
        {"topic": state, "value_template": "{{ 'online' if value_json.online else 'offline' }}"}
    ]
    components = {}
    for which in ("a", "b"):
        label = which.upper()
        components["input_{}".format(which)] = {
            "p": "sensor",
            "unique_id": "{}_input_{}".format(uid, which),
            "name": "Input {}".format(label),
            "icon": "mdi:printer-3d-nozzle",
            "device_class": "enum",
            "options": list(SENSOR_STATES),
            "value_template": "{{{{ value_json.input_{} }}}}".format(which),
            "availability": input_availability,
        }
        components["input_{}_event".format(which)] = {
            "p": "event",
            "unique_id": "{}_input_{}_event".format(uid, which),
            "name": "Input {} event".format(label),
            "icon": "mdi:swap-horizontal",
            "state_topic": event_topic(prefix, device_id, which),
            "event_types": list(EVENT_TYPES),
        }
        components["input_{}_percent".format(which)] = {
            "p": "sensor",
            "unique_id": "{}_input_{}_percent".format(uid, which),
            "name": "Input {} remaining (estimate)".format(label),
            "icon": "mdi:percent-circle-outline",
            "unit_of_measurement": "%",
            "state_class": "measurement",
            "value_template": "{{{{ value_json.input_{}_percent }}}}".format(which),
            "availability": input_availability,
            # FlowQ estimates this from roll size and usage; it is not measured.
            "enabled_by_default": False,
        }
    components["online"] = {
        "p": "binary_sensor",
        "unique_id": "{}_online".format(uid),
        "name": "Online",
        "device_class": "connectivity",
        "value_template": "{{ 'ON' if value_json.online else 'OFF' }}",
    }
    components["last_update"] = {
        "p": "sensor",
        "unique_id": "{}_last_update".format(uid),
        "name": "Last update",
        "device_class": "timestamp",
        "entity_category": "diagnostic",
        "value_template": "{{ value_json.last_update }}",
        "json_attributes_topic": attributes_topic(prefix, device_id),
    }
    device = {"ids": [uid], "name": name or "InfinityFlow S1+", "mf": "InfinityFlow", "mdl": "S1+"}
    if firmware: device["sw"] = firmware
    payload = {
        "dev": device,
        "o": ORIGIN,
        "state_topic": state,
        "availability": app_availability,
        "availability_mode": "all",
        "qos": 1,
        "cmps": components,
    }
    return device_config_topic(discovery_prefix, node_id, device_id), payload


def monitor_config(prefix, discovery_prefix, node_id, lwt_topic=None):
    """(topic, payload) for the shared "InfinityFlow monitor" device.

    Its "FlowQ connected" sensor reads the app status topic, which the app republishes as a
    heartbeat; expire_after turns it unavailable if the app stops publishing (wedged or dead).
    """
    uid = "{}_monitor".format(node_id)
    component = {
        "p": "binary_sensor",
        "unique_id": "{}_flowq_connected".format(uid),
        "name": "FlowQ connected",
        "device_class": "connectivity",
        "state_topic": status_topic(prefix),
        "payload_on": "online",
        "payload_off": "offline",
        "expire_after": HEARTBEAT_EXPIRE_AFTER,
    }
    if lwt_topic: component["availability"] = [{"topic": lwt_topic}]
    payload = {
        "dev": {"ids": [uid], "name": "InfinityFlow monitor", "mf": "ha-infinityflow-s1plus", "sw": VERSION},
        "o": ORIGIN,
        "qos": 1,
        "cmps": {"flowq_connected": component},
    }
    return monitor_config_topic(discovery_prefix, node_id), payload


def removal(topic):
    """(topic, payload) that removes a discovered device: an empty retained config."""
    return topic, ""
