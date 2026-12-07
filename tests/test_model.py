from infinityflow_model import LinkStatus, Tracker, event_type_for, normalize_state


def rest(state_a="sleep", state_b="loaded", online=True, device_id="dev-1", **extra):
    record = {"id": device_id, "name": "S1", "state_a": state_a, "state_b": state_b,
              "state_a_percent": 50.0, "state_b_percent": 100.0, "online": online}
    record.update(extra)
    return [record]


def state_msg(a, b, device_id="dev-1"):
    return {"resource": "State", "action": "update", "id": device_id, "patch": [{"state": a}, {"state": b}]}


def events(result):
    return [(e.device_id, e.input, e.event_type, e.from_state, e.to_state) for e in result.events]


def test_first_snapshot_seeds_without_events():
    tracker = Tracker()
    result = tracker.apply_rest(rest(), "t1")
    assert events(result) == []
    assert result.new_devices == {"dev-1"}
    assert tracker.devices["dev-1"].state_payload()["input_a"] == "sleep"


def test_transitions_fire_events_and_duplicates_do_not():
    tracker = Tracker()
    tracker.apply_rest(rest(), "t1")
    assert events(tracker.apply_message(state_msg("sleep", "unloaded"))) == [("dev-1", "b", "empty", "loaded", "unloaded")]
    assert events(tracker.apply_message(state_msg("sleep", "unloaded"))) == []
    # A resync snapshot with the same state is silent; a changed one reconciles with events.
    assert events(tracker.apply_rest(rest("sleep", "unloaded"))) == []
    assert events(tracker.apply_rest(rest("unloaded", "unloaded"))) == [("dev-1", "a", "empty", "sleep", "unloaded")]


def test_reload_from_empty_is_loaded_even_when_it_goes_straight_to_active():
    assert event_type_for("unloaded", "active") == "loaded"
    assert event_type_for("unloaded", "loaded") == "loaded"
    assert event_type_for("active", "sleep") == "sleep"
    assert event_type_for("sleep", "active") == "active"
    assert event_type_for("active", "unloaded") == "empty"
    assert event_type_for("sleep", "unknown") == "unknown"


def test_unknown_states_are_normalized_and_raw_kept():
    tracker = Tracker()
    tracker.apply_rest(rest(), "t1")
    result = tracker.apply_message(state_msg("jammed", "loaded"))
    assert events(result) == [("dev-1", "a", "unknown", "sleep", "unknown")]
    device = tracker.devices["dev-1"]
    assert device.attributes_payload()["raw_state_a"] == "jammed"
    assert normalize_state(None) is None


def test_untracked_devices_and_malformed_frames_are_ignored():
    tracker = Tracker(["dev-1"])
    tracker.apply_rest(rest() + rest(device_id="dev-2"), "t1")
    assert set(tracker.devices) == {"dev-1"}
    assert events(tracker.apply_message(state_msg("unloaded", "unloaded", "dev-2"))) == []
    for bad in (None, "x", {}, {"resource": "State", "action": "update", "id": "dev-1", "patch": [{"state": "unloaded"}]},
                {"resource": "State", "action": "update", "id": "dev-1", "patch": "nope"}):
        assert tracker.apply_message(bad).changed == set()


def test_filament_session_updates_percent_by_position():
    tracker = Tracker()
    tracker.apply_rest(rest(), "t1")
    msg = {"resource": "FilamentSession", "action": "update", "id": "sess",
           "patch": {"s1plus_id": "dev-1", "position": 1, "percent": 42.0}}
    result = tracker.apply_message(msg, "t2")
    assert result.changed == {"dev-1"} and result.events == []
    assert tracker.devices["dev-1"].state_payload()["input_b_percent"] == 42.0
    assert tracker.apply_message(msg, "t3").changed == set()  # FlowQ sometimes sends these twice
    assert tracker.devices["dev-1"].last_update == "t2"


def test_s1plus_online_updates():
    tracker = Tracker()
    tracker.apply_rest(rest(), "t1")
    msg = {"resource": "S1Plus", "action": "update", "id": "dev-1",
           "patch": {"online": False, "marked_for_udpate": False, "updating": False, "firmware_version": "v2.0.1"}}
    tracker.apply_message(msg)
    assert tracker.devices["dev-1"].state_payload()["online"] is False


def test_attributes_drop_account_identifiers():
    tracker = Tracker()
    tracker.apply_rest(rest(owner="u", group="g", mac_address="m"), "t1")
    flowq = tracker.devices["dev-1"].attributes_payload()["flowq"]
    assert not {"owner", "group", "mac_address", "id"} & set(flowq)


def test_link_status_grace_covers_routine_reconnects():
    link = LinkStatus(grace=30)
    assert not link.online(0)          # never connected yet
    link.up(1)
    assert link.online(2)
    link.down(300)                     # FlowQ closes the socket every 300 s
    assert link.online(301)
    link.up(302)
    link.down(600)
    link.down(605)                     # repeated failures keep the original down time
    assert link.online(629)
    assert not link.online(631)
