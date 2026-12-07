"""AppDaemon app: reports InfinityFlow S1+ filament state to Home Assistant over MQTT discovery.

Reads the FlowQ cloud (infinityflow_flowq), tracks state (infinityflow_model) and publishes HA
discovery, retained state and event entities through AppDaemon's MQTT plugin. It only reports:
Home Assistant automations decide what to do (e.g. pause a printer when both inputs are empty).

Config (apps.yaml):
    infinityflow_s1plus:
      module: infinityflow_s1plus
      class: InfinityFlowS1Plus
      flowq_email: !secret flowq_email
      flowq_password: !secret flowq_password
      devices: all                      # or a list of FlowQ S1+ ids
      mqtt_namespace: mqtt              # namespace of the MQTT plugin in appdaemon.yaml
      lwt_topic: appdaemon_mqtt_client/status   # the MQTT plugin's will topic
      topic_prefix: infinityflow_s1plus # optional
      node_id: infinityflow_s1plus      # optional; prefixes HA unique ids
      discovery_prefix: homeassistant   # optional

Based on pietou-projects/infinity-flow-s1plus-klipper-watcher (MIT, Team Factory).
"""

import asyncio
import datetime
import json
import time

import aiohttp
import mqttapi as mqtt

import infinityflow_discovery as discovery
from infinityflow_flowq import FlowQClient
from infinityflow_model import LinkStatus, Tracker

HEARTBEAT_TICK = 5
HEARTBEAT_REPUBLISH = 30
LINK_GRACE = 30


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


class _FlowQHandler:
    """Adapter between FlowQClient's callbacks and the app (keeps them off the ADAPI namespace)."""

    def __init__(self, app):
        self.app = app

    async def on_connected(self):
        self.app.log("FlowQ websocket connected", level="DEBUG")

    async def on_devices(self, devices, reason):
        await self.app.handle_devices(devices, reason)

    async def on_message(self, message):
        await self.app.handle_result(self.app.tracker.apply_message(message, now_iso()))

    async def on_disconnected(self, reason):
        self.app.link.down(time.monotonic())
        self.app.log("FlowQ websocket ended: {}".format(reason), level="DEBUG")


class InfinityFlowS1Plus(mqtt.Mqtt):
    async def initialize(self):
        args = self.args
        self.ns = args.get("mqtt_namespace", "mqtt")
        self.prefix = args.get("topic_prefix", "infinityflow_s1plus")
        self.node_id = args.get("node_id", "infinityflow_s1plus")
        self.discovery_prefix = args.get("discovery_prefix", "homeassistant")
        self.lwt_topic = args.get("lwt_topic")
        devices = args.get("devices", "all")
        device_ids = None if devices in (None, "all", "ALL") else [str(d) for d in devices]
        self.tracker = Tracker(device_ids)
        self.link = LinkStatus(grace=float(args.get("link_grace", LINK_GRACE)))
        self.discovered = {}
        self.ignored = set()
        self.status = None
        self.status_time = 0.0
        self.http = aiohttp.ClientSession()
        self.client = FlowQClient(
            self.http,
            args["flowq_email"],
            args["flowq_password"],
            log=self._flowq_log,
            poll_interval=float(args.get("poll_interval", 60)),
        )
        await self.listen_event(self._on_mqtt_event, "MQTT_MESSAGE", namespace=self.ns)
        await self._publish_monitor()
        await self._publish_status(force=True)
        self.tasks = [
            asyncio.create_task(self.client.run(_FlowQHandler(self))),
            asyncio.create_task(self._heartbeat()),
        ]
        self.log("Started: devices={}, topic prefix '{}', node id '{}'".format(devices, self.prefix, self.node_id))

    async def terminate(self):
        for task in getattr(self, "tasks", []): task.cancel()
        await asyncio.gather(*getattr(self, "tasks", []), return_exceptions=True)
        if getattr(self, "http", None): await self.http.close()
        await self._publish(discovery.status_topic(self.prefix), "offline", retain=True)
        self.log("Stopped; status set offline")

    # ---- FlowQ -> state ---------------------------------------------------------------

    def _flowq_log(self, message, level="INFO"):
        self.log(message, level=level)

    async def handle_devices(self, devices, reason):
        for record in devices:
            device_id = record.get("id") if isinstance(record, dict) else None
            if device_id and not self.tracker.tracks(device_id) and device_id not in self.ignored:
                self.ignored.add(device_id)
                self.log("Ignoring S1+ '{}' (not in devices list)".format(record.get("name")))
        await self.handle_result(self.tracker.apply_rest(devices, now_iso()))
        if reason == "resync":
            self.link.up(time.monotonic())
            await self._publish_status()

    async def handle_result(self, result):
        for device_id in sorted(result.changed | result.new_devices):
            device = self.tracker.devices[device_id]
            # Wait until both inputs are known so HA never sees a half-empty state.
            if device.seeded():
                if self.discovered.get(device_id) != (device.name, device.firmware_version): await self._publish_device_discovery(device)
                await self._publish_device_state(device)
        for event in result.events:
            device = self.tracker.devices[event.device_id]
            self.log("{} input {}: {} ({} -> {})".format(device.name, event.input.upper(), event.event_type, event.from_state, event.to_state))
            await self._publish(discovery.event_topic(self.prefix, event.device_id, event.input), event.payload())

    # ---- MQTT publishing ------------------------------------------------------------------

    async def _publish(self, topic, payload, retain=False):
        if not isinstance(payload, str): payload = json.dumps(payload)
        try:
            result = self.mqtt_publish(topic, payload, qos=1, retain=retain, namespace=self.ns)
            if asyncio.isfuture(result) or asyncio.iscoroutine(result): await result
        except Exception as e:  # noqa: BLE001  a failed publish must not kill the app
            self.log("MQTT publish to {} failed: {}".format(topic, e), level="WARNING")

    async def _publish_monitor(self):
        topic, payload = discovery.monitor_config(self.prefix, self.discovery_prefix, self.node_id, self.lwt_topic)
        await self._publish(topic, payload, retain=True)

    async def _publish_device_discovery(self, device):
        topic, payload = discovery.device_config(
            self.prefix, self.discovery_prefix, self.node_id, device.device_id, device.name, device.firmware_version, self.lwt_topic
        )
        await self._publish(topic, payload, retain=True)
        self.discovered[device.device_id] = (device.name, device.firmware_version)

    async def _publish_device_state(self, device):
        await self._publish(discovery.attributes_topic(self.prefix, device.device_id), device.attributes_payload(), retain=True)
        await self._publish(discovery.state_topic(self.prefix, device.device_id), device.state_payload(), retain=True)

    async def _publish_status(self, force=False):
        now = time.monotonic()
        status = "online" if self.link.online(now) else "offline"
        due = now - self.status_time >= HEARTBEAT_REPUBLISH
        if force or due or status != self.status:
            if status != self.status: self.log("Monitor status: {}".format(status))
            self.status = status
            self.status_time = now
            await self._publish(discovery.status_topic(self.prefix), status, retain=True)

    async def _heartbeat(self):
        while True:
            await asyncio.sleep(HEARTBEAT_TICK)
            await self._publish_status()

    async def _on_mqtt_event(self, event_name, data, kwargs):
        """The MQTT plugin reconnected to the broker: republish everything retained."""
        if isinstance(data, dict) and data.get("state") == "Connected":
            self.log("MQTT reconnected; republishing discovery and state")
            await self._publish_monitor()
            for device in self.tracker.devices.values():
                if device.seeded():
                    await self._publish_device_discovery(device)
                    await self._publish_device_state(device)
            await self._publish_status(force=True)
