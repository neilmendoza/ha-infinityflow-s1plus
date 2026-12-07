"""Replay sanitized Phase 0 captures (tests/fixtures/) through the tracker.

Expected sequences were checked against what was done at the S1+ on 2026-12-06.
"""

import json
import pathlib

import pytest

from infinityflow_model import Tracker

FIXTURES = pathlib.Path(__file__).parent / "fixtures"


def replay(name, device_id="device-1"):
    tracker = Tracker([device_id])
    seen = []
    for line in (FIXTURES / name).read_text().splitlines():
        record = json.loads(line)
        if record["kind"] == "rest_devices": result = tracker.apply_rest(record["data"], record["t"])
        elif record["kind"] == "ws_in": result = tracker.apply_message(record["data"], record["t"])
        else: result = None
        if result: seen += [(e.input, e.event_type, e.from_state, e.to_state) for e in result.events]
    return seen, tracker.devices[device_id]


@pytest.mark.parametrize("name", ["baseline.jsonl", "devices.jsonl"])
def test_idle_captures_emit_nothing(name):
    seen, _ = replay(name)
    assert seen == []


def test_load_b():
    seen, device = replay("load-b.jsonl")
    assert seen == [("b", "loaded", "unloaded", "loaded")]
    assert device.percent_b == 100.0


def test_unload_both_then_reload_a():
    # Pulled B, then pulled A (it flickers active/sleep while being pulled), then reloaded A.
    # Two 300 s server disconnects + resyncs happen in this capture and add nothing.
    seen, device = replay("unload-both-reload-a.jsonl")
    assert seen == [
        ("b", "empty", "loaded", "unloaded"),
        ("a", "active", "sleep", "active"),
        ("a", "sleep", "active", "sleep"),
        ("a", "active", "sleep", "active"),
        ("a", "empty", "active", "unloaded"),
        ("a", "loaded", "unloaded", "active"),
        ("a", "sleep", "active", "sleep"),
    ]
    assert (device.input_a, device.input_b) == ("sleep", "unloaded")


def test_power_cycle_reports_offline_then_online():
    tracker = Tracker(["device-1"])
    online_values = []
    for line in (FIXTURES / "s1-power-cycle.jsonl").read_text().splitlines():
        record = json.loads(line)
        if record["kind"] == "ws_in":
            tracker.apply_message(record["data"])
            online_values.append(tracker.devices["device-1"].online if "device-1" in tracker.devices else None)
        elif record["kind"] == "rest_devices":
            tracker.apply_rest(record["data"])
    assert False in online_values
    assert online_values[-1] is True
