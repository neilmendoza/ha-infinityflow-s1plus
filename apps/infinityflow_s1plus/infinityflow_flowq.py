"""Async FlowQ cloud client (aiohttp only, no AppDaemon imports).

Endpoints and the resync-after-connect approach come from
pietou-projects/infinity-flow-s1plus-klipper-watcher (MIT, Team Factory). These are internal,
undocumented FlowQ interfaces and may change without notice.

Behaviour observed in Phase 0 (2026-12):
- The websocket is silent unless something changes; JSON pings get no reply.
- The server closes the websocket every 300 s ("Connection timeout", code 1000). That is
  normal: reconnect at once and resync over REST, which covers the ~1-2 s gap.
- Access tokens last 1 h; an expired one gets HTTP 498 "Access token is expired."

Live smoke check (prints normalized updates; credentials from dev/.env):
    python apps/infinityflow_s1plus/infinityflow_flowq.py [--minutes N]
"""

import asyncio
import json
import time

import aiohttp

API = "https://api.infinityflow3d.com/api"
WS_URL = "wss://ws.infinityflow3d.com/ws"
AUTH_EXPIRED_STATUSES = (401, 498)


class FlowQError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class FlowQClient:
    """Logs in, keeps the access token fresh and streams S1+ updates to a handler.

    The handler is any object with these coroutines:
        on_connected()                 websocket open (before the resync)
        on_devices(devices, reason)    REST device list; reason "resync" or "poll"
        on_message(message)            one decoded websocket frame (dict)
        on_disconnected(reason)        websocket ended or a connect attempt failed
    """

    def __init__(
        self,
        http,
        email,
        password,
        log=None,
        refresh_after=50 * 60,
        poll_interval=60,
        ping_interval=15,
        backoff_min=1,
        backoff_max=60,
        api=API,
        ws_url=WS_URL,
    ):
        self.http = http
        self.email = email
        self.password = password
        self.log = log or (lambda message, level="INFO": None)
        self.refresh_after = refresh_after
        self.poll_interval = poll_interval
        self.ping_interval = ping_interval
        self.backoff_min = backoff_min
        self.backoff_max = backoff_max
        self.api = api
        self.ws_url = ws_url
        self.timeout = aiohttp.ClientTimeout(total=15)
        self.access_token = None
        self.refresh_token = None
        self.token_time = 0.0

    # ---- REST -------------------------------------------------------------------------

    def token_due(self):
        return self.access_token is None or time.monotonic() - self.token_time >= self.refresh_after

    async def _call(self, method, path, payload=None, auth=False):
        headers = {"Authorization": "Bearer " + self.access_token} if auth else None
        async with self.http.request(method, self.api + path, json=payload, headers=headers, timeout=self.timeout) as resp:
            body = await resp.text()
            if resp.status >= 400: raise FlowQError("{} {} -> {} {}".format(method, path, resp.status, body[:200]), resp.status)
            return json.loads(body)

    async def login(self):
        self.log("FlowQ login")
        data = await self._call("POST", "/v1/identity/login", {"email": self.email, "password": self.password})
        self.access_token = data["access_token"]
        self.refresh_token = data["refresh_token"]
        self.token_time = time.monotonic()

    async def refresh(self):
        """Refresh the access token; fall back to a full login if the refresh token is refused."""
        try:
            data = await self._call("POST", "/v1/identity/token/refresh", {"refresh_token": self.refresh_token})
            self.access_token = data["access_token"]
            if data.get("refresh_token"): self.refresh_token = data["refresh_token"]
            self.token_time = time.monotonic()
            self.log("FlowQ access token refreshed")
        except (FlowQError, aiohttp.ClientError, asyncio.TimeoutError, KeyError, ValueError) as e:
            self.log("FlowQ token refresh failed ({}); logging in again".format(e), "WARNING")
            await self.login()

    async def ensure_token(self):
        if self.access_token is None: await self.login()
        elif self.token_due(): await self.refresh()

    async def _authed(self, method, path):
        """Authenticated call; on 401/498 refresh the token once and retry."""
        await self.ensure_token()
        try:
            result = await self._call(method, path, auth=True)
        except FlowQError as e:
            if e.status not in AUTH_EXPIRED_STATUSES: raise
            self.log("FlowQ token rejected ({}); refreshing".format(e.status))
            await self.refresh()
            result = await self._call(method, path, auth=True)
        return result

    async def ws_token(self):
        return (await self._authed("GET", "/v1/identity/ws/token"))["token"]

    async def devices(self):
        data = await self._authed("GET", "/v1/s1plus/devices")
        return data if isinstance(data, list) else data.get("devices", [])

    # ---- websocket loop -----------------------------------------------------------------

    async def run(self, handler):
        """Connect, resync, stream; reconnect forever. Returns only when cancelled."""
        backoff = self.backoff_min
        while True:
            connected = False
            try:
                await self.ensure_token()
                token = await self.ws_token()
                async with self.http.ws_connect(self.ws_url, params={"token": token}, timeout=aiohttp.ClientWSTimeout(ws_close=10)) as ws:
                    connected = True
                    backoff = self.backoff_min
                    await handler.on_connected()
                    await handler.on_devices(await self.devices(), "resync")
                    reason = await self._stream(ws, handler)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001  any failure means: report, back off, retry
                reason = "error: {}: {}".format(type(e).__name__, e)
            await handler.on_disconnected(reason)
            delay = self.backoff_min if connected else backoff
            if not connected: backoff = min(backoff * 2, self.backoff_max)
            if reason != "token refresh due":
                self.log("FlowQ websocket ended ({}); reconnecting in {} s".format(reason, delay))
                await asyncio.sleep(delay)

    async def _stream(self, ws, handler):
        tasks = [asyncio.create_task(self._pinger(ws)), asyncio.create_task(self._poller(handler))]
        try:
            reason = None
            while reason is None:
                if self.token_due(): reason = "token refresh due"
                else:
                    try:
                        msg = await ws.receive(timeout=1.0)
                    except asyncio.TimeoutError:
                        msg = None
                    if msg is not None: reason = await self._dispatch(ws, msg, handler)
                for task in tasks:
                    if reason is None and task.done() and not task.cancelled() and task.exception():
                        reason = "background task failed: {}".format(task.exception())
            return reason
        finally:
            for task in tasks: task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _dispatch(self, ws, msg, handler):
        reason = None
        if msg.type == aiohttp.WSMsgType.TEXT:
            try:
                message = json.loads(msg.data)
            except ValueError:
                message = None
                self.log("FlowQ non-JSON frame ignored: {}".format(msg.data[:120]), "DEBUG")
            if isinstance(message, dict): await handler.on_message(message)
        elif msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED):
            reason = "closed by server (code={}, {})".format(ws.close_code, msg.extra)
        elif msg.type == aiohttp.WSMsgType.ERROR:
            reason = "websocket error: {}".format(ws.exception())
        return reason

    async def _pinger(self, ws):
        # FlowQ never answers these, but upstream sends them and they are harmless.
        while True:
            await ws.send_str(json.dumps({"type": "ping"}))
            await asyncio.sleep(self.ping_interval)

    async def _poller(self, handler):
        """Periodic REST snapshot: reconciles missed websocket events. Failures are logged, not fatal."""
        while True:
            await asyncio.sleep(self.poll_interval)
            try:
                devices = await self.devices()
            except (FlowQError, aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
                devices = None
                self.log("FlowQ poll failed: {}".format(e), "WARNING")
            if devices is not None: await handler.on_devices(devices, "poll")


# ---- live smoke check -------------------------------------------------------------------

def _load_dev_env():
    import os
    import pathlib

    values = {}
    env_file = pathlib.Path(__file__).resolve().parents[2] / "dev" / ".env"
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip()
    for key in ("FLOWQ_EMAIL", "FLOWQ_PASSWORD", "FLOWQ_DEVICE_ID"):
        if os.environ.get(key): values[key] = os.environ[key]
    return values


async def _smoke(minutes):
    import datetime

    from infinityflow_model import Tracker

    env = _load_dev_env()

    def stamp():
        return datetime.datetime.now().astimezone().isoformat(timespec="seconds")

    def say(message, level="INFO"):
        print("[{}] {:7} {}".format(time.strftime("%H:%M:%S"), level, message), flush=True)

    class PrintHandler:
        def __init__(self):
            self.tracker = Tracker()

        def report(self, result):
            for event in result.events:
                name = self.tracker.devices[event.device_id].name
                say("EVENT {} input {}: {} ({} -> {})".format(name, event.input.upper(), event.event_type, event.from_state, event.to_state))
            for device_id in sorted(result.changed):
                device = self.tracker.devices[device_id]
                say("STATE {}: {}".format(device.name, device.state_payload()))

        async def on_connected(self):
            say("connected")

        async def on_devices(self, devices, reason):
            say("REST {} ({} devices)".format(reason, len(devices)))
            self.report(self.tracker.apply_rest(devices, stamp()))

        async def on_message(self, message):
            self.report(self.tracker.apply_message(message, stamp()))

        async def on_disconnected(self, reason):
            say("disconnected: {}".format(reason))

    async with aiohttp.ClientSession() as http:
        client = FlowQClient(http, env["FLOWQ_EMAIL"], env["FLOWQ_PASSWORD"], log=say)
        try:
            await asyncio.wait_for(client.run(PrintHandler()), timeout=minutes * 60)
        except asyncio.TimeoutError:
            say("time limit reached")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="FlowQ client live smoke check")
    parser.add_argument("--minutes", type=float, default=2.0)
    try:
        asyncio.run(_smoke(parser.parse_args().minutes))
    except KeyboardInterrupt:
        pass
