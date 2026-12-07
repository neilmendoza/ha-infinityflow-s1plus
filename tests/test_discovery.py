import json

import infinityflow_discovery as d


def build(lwt="appdaemon/status"):
    return d.device_config("ifs", "homeassistant", "infinityflow_s1plus", "dev-1", "S1 Plus One", "v2.0.1", lwt)


def test_device_config_topic_and_identity():
    topic, payload = build()
    assert topic == "homeassistant/device/infinityflow_s1plus_dev-1/config"
    assert payload["dev"]["ids"] == ["infinityflow_s1plus_dev-1"]
    assert payload["dev"]["name"] == "S1 Plus One" and payload["dev"]["sw"] == "v2.0.1"
    assert payload["state_topic"] == "ifs/dev-1/state"
    json.dumps(payload)  # must serialize


def test_unique_ids_are_unique_and_stable():
    _, payload = build()
    ids = [c["unique_id"] for c in payload["cmps"].values()]
    assert len(ids) == len(set(ids))
    assert all(i.startswith("infinityflow_s1plus_dev-1_") for i in ids)
    assert set(payload["cmps"]) == {"input_a", "input_b", "input_a_event", "input_b_event",
                                    "input_a_percent", "input_b_percent", "online", "last_update"}


def test_input_sensors_go_unavailable_when_s1_offline_or_app_down():
    _, payload = build()
    for key in ("input_a", "input_b", "input_a_percent", "input_b_percent"):
        topics = [a["topic"] for a in payload["cmps"][key]["availability"]]
        assert topics == ["ifs/status", "appdaemon/status", "ifs/dev-1/state"]
    assert payload["availability_mode"] == "all"
    assert payload["cmps"]["input_a"]["options"] == ["active", "loaded", "sleep", "unloaded", "unknown"]


def test_events_and_percent_settings():
    _, payload = build()
    event = payload["cmps"]["input_b_event"]
    assert event["p"] == "event" and event["state_topic"] == "ifs/dev-1/input_b/event"
    assert event["event_types"] == ["empty", "loaded", "active", "sleep", "unknown"]
    assert payload["cmps"]["input_a_percent"]["enabled_by_default"] is False


def test_lwt_is_optional():
    _, payload = build(lwt=None)
    assert payload["availability"] == [{"topic": "ifs/status"}]


def test_monitor_heartbeat_expires():
    topic, payload = d.monitor_config("ifs", "homeassistant", "infinityflow_s1plus", "appdaemon/status")
    assert topic == "homeassistant/device/infinityflow_s1plus_monitor/config"
    component = payload["cmps"]["flowq_connected"]
    assert component["state_topic"] == "ifs/status" and component["expire_after"] == 90
    assert d.removal(topic) == (topic, "")
