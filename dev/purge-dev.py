"""Remove the dev install's retained MQTT messages, which deletes its devices from Home Assistant.

Finds every retained message under the dev discovery configs, the dev topic prefix and the
laptop AppDaemon status topic, then clears each by publishing an empty retained payload.
Broker login comes from dev/.env. Stop dev/run-appdaemon.sh first or it republishes them.

    python dev/purge-dev.py --dry-run     # list what would be removed
    python dev/purge-dev.py
"""

import argparse
import pathlib
import time

import paho.mqtt.client as mqtt

DEV_DIR = pathlib.Path(__file__).resolve().parent


def load_env():
    values = {}
    for line in (DEV_DIR / ".env").read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    return values


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--node-id", default="infinityflow_s1plus_dev")
    parser.add_argument("--prefix", default="infinityflow_s1plus_dev")
    parser.add_argument("--discovery-prefix", default="homeassistant")
    parser.add_argument("--status-topic", default="appdaemon_dev_laptop/status")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    env = load_env()

    patterns = [
        "{}/device/+/config".format(args.discovery_prefix),
        "{}/#".format(args.prefix),
        args.status_topic,
    ]
    found = set()
    config_start = "{}/device/{}_".format(args.discovery_prefix, args.node_id)

    def on_connect(client, userdata, flags, reason_code, properties=None):
        for pattern in patterns: client.subscribe(pattern, qos=1)

    def on_message(client, userdata, msg):
        is_config = msg.topic.startswith(args.discovery_prefix + "/device/")
        ours = not is_config or msg.topic.startswith(config_start)
        if msg.retain and msg.payload and ours: found.add(msg.topic)

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="infinityflow-dev-purge")
    client.username_pw_set(env["MQTT_USERNAME"], env["MQTT_PASSWORD"])
    client.on_connect = on_connect
    client.on_message = on_message
    client.connect(env["MQTT_HOST"], int(env.get("MQTT_PORT", 1883)), 30)
    client.loop_start()
    time.sleep(3)  # retained messages arrive right after subscribing

    for topic in sorted(found):
        print(("would clear " if args.dry_run else "clearing ") + topic)
        if not args.dry_run: client.publish(topic, b"", qos=1, retain=True).wait_for_publish(5)
    print("{} retained topic(s) {}".format(len(found), "found" if args.dry_run else "cleared"))
    client.loop_stop()
    client.disconnect()


if __name__ == "__main__":
    main()
