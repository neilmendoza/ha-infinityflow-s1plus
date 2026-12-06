"""FlowQ probe (Phase 0): record raw S1+ REST and websocket traffic to JSONL.

Development tool only. Not deployed to AppDaemon.

FlowQ endpoints and the A/B state mapping come from
pietou-projects/infinity-flow-s1plus-klipper-watcher (MIT, Team Factory).

Usage (from the repo root, in the infinityflow-venv env):
    python dev/probe.py devices
    python dev/probe.py capture --label run-a-empty
    python dev/probe.py capture --label refresh-test --refresh-after 60 --minutes 5
    python dev/probe.py capture --label no-refresh --no-refresh --minutes 75

While capturing, type a note and press Enter ("pulling A now"); it is
timestamped into the capture. Ctrl+C stops.

Captures go to dev/captures/ (gitignored). Tokens and passwords are never
written; any key that looks like a secret is redacted before writing.
"""

import argparse
import asyncio
import datetime
import json
import os
import pathlib
import sys
import time

import aiohttp

API = "https://api.infinityflow3d.com/api"
WS_URL = "wss://ws.infinityflow3d.com/ws"

PING_INTERVAL = 15
DEFAULT_POLL_INTERVAL = 30
DEFAULT_REFRESH_AFTER = 50 * 60
BACKOFF_MIN = 1
BACKOFF_MAX = 60
HTTP_TIMEOUT = aiohttp.ClientTimeout(total=15)

DEV_DIR = pathlib.Path(__file__).resolve().parent
CAPTURE_DIR = DEV_DIR / "captures"
SECRET_KEY_PARTS = ("token", "password", "secret", "authorization")


def load_env():
    """Read dev/.env (KEY=VALUE lines); real environment variables win."""
    values = {}
    env_file = DEV_DIR / ".env"
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip()
    for key in ("FLOWQ_EMAIL", "FLOWQ_PASSWORD", "FLOWQ_DEVICE_ID"):
        if os.environ.get(key): values[key] = os.environ[key]
    return values


def redact(obj):
    if isinstance(obj, dict):
        out = {}
        for key, value in obj.items():
            if any(part in str(key).lower() for part in SECRET_KEY_PARTS): out[key] = "<redacted>"
            else: out[key] = redact(value)
        return out
    if isinstance(obj, list): return [redact(item) for item in obj]
    return obj


def now_iso():
    return datetime.datetime.now().astimezone().isoformat(timespec="milliseconds")


def stamp():
    return datetime.datetime.now().strftime("%Y%m%d-%H%M%S")


def say(message):
    print("[{}] {}".format(time.strftime("%H:%M:%S"), message), flush=True)


def short_id(device_id):
    text = str(device_id)
    if len(text) > 10: text = text[:4] + "…" + text[-4:]
    return text


class Recorder:
    def __init__(self, path):
        CAPTURE_DIR.mkdir(exist_ok=True)
        self.path = path
        self.file = open(path, "a", encoding="utf-8")

    def write(self, kind, data=None, **extra):
        record = {"t": now_iso(), "mono": round(time.monotonic(), 3), "kind": kind}
        record.update(extra)
        if data is not None: record["data"] = redact(data)
        self.file.write(json.dumps(record, ensure_ascii=False) + "\n")
        self.file.flush()

    def close(self):
        self.file.close()


class FlowQError(Exception):
    pass


class FlowQ:
    """Minimal async FlowQ client: login, token refresh, WS token, device list."""

    def __init__(self, http, email, password, recorder=None):
        self.http = http
        self.email = email
        self.password = password
        self.recorder = recorder
        self.access_token = None
        self.refresh_token = None
        self.access_token_time = 0.0

    def token_age(self):
        return time.monotonic() - self.access_token_time

    def note(self, kind, **extra):
        if self.recorder: self.recorder.write(kind, **extra)

    async def _post_json(self, path, payload):
        async with self.http.post(API + path, json=payload, timeout=HTTP_TIMEOUT) as resp:
            body = await resp.text()
            if resp.status >= 400: raise FlowQError("POST {} -> {} {}".format(path, resp.status, body[:300]))
            return json.loads(body)

    async def login(self):
        say("FlowQ login...")
        data = await self._post_json("/v1/identity/login", {"email": self.email, "password": self.password})
        self.access_token = data["access_token"]
        self.refresh_token = data["refresh_token"]
        self.access_token_time = time.monotonic()
        # Only key names: the values are secrets.
        self.note("auth", action="login", ok=True, response_keys=sorted(data.keys()))
        say("FlowQ login OK.")

    async def refresh(self):
        say("Refreshing FlowQ access token...")
        try:
            data = await self._post_json("/v1/identity/token/refresh", {"refresh_token": self.refresh_token})
            self.access_token = data["access_token"]
            if data.get("refresh_token"): self.refresh_token = data["refresh_token"]
            self.access_token_time = time.monotonic()
            self.note("auth", action="refresh", ok=True, response_keys=sorted(data.keys()))
            say("Access token refreshed.")
        except (FlowQError, aiohttp.ClientError, asyncio.TimeoutError, KeyError) as e:
            self.note("auth", action="refresh", ok=False, error=str(e))
            say("Refresh failed ({}); logging in again.".format(e))
            await self.login()

    async def _get(self, path):
        headers = {"Authorization": "Bearer " + self.access_token}
        async with self.http.get(API + path, headers=headers, timeout=HTTP_TIMEOUT) as resp:
            body = await resp.text()
            if resp.status >= 400: raise FlowQError("GET {} -> {} {}".format(path, resp.status, body[:300]))
            return json.loads(body)

    async def ws_token(self):
        try:
            data = await self._get("/v1/identity/ws/token")
        except FlowQError as e:
            say("WS token refused ({}); refreshing.".format(e))
            await self.refresh()
            data = await self._get("/v1/identity/ws/token")
        return data["token"]

    async def devices_raw(self):
        return await self._get("/v1/s1plus/devices")


def device_list(raw):
    if isinstance(raw, list): return raw
    if isinstance(raw, dict): return raw.get("devices", [])
    return []


def summarize_device(device, highlight_id=None):
    mark = "*" if highlight_id and device.get("id") == highlight_id else " "
    return "{}id={} A={} ({}%) B={} ({}%) online={}".format(
        mark,
        short_id(device.get("id")),
        device.get("state_a"),
        device.get("state_a_percent"),
        device.get("state_b"),
        device.get("state_b_percent"),
        device.get("online"),
    )


def summarize_frame(message):
    """One-line description of a WS frame for the live terminal view."""
    if not isinstance(message, dict): return "non-object frame: {}".format(str(message)[:200])
    if message.get("type") == "pong": return "pong"
    if message.get("resource") == "State" and message.get("action") == "update":
        patch = message.get("patch") or []
        parts = []
        for index, item in enumerate(patch):
            label = "A" if index == 0 else "B" if index == 1 else "#{}".format(index)
            parts.append("{}={}".format(label, item.get("state") if isinstance(item, dict) else item))
        extra = "" if len(patch) == 2 else "  (patch has {} entries!)".format(len(patch))
        return "State id={} {}{}".format(short_id(message.get("id")), " ".join(parts), extra)
    keys = ",".join(sorted(message.keys()))
    return "OTHER resource={} action={} type={} keys=[{}] {}".format(
        message.get("resource"), message.get("action"), message.get("type"), keys, json.dumps(message)[:300]
    )


async def cmd_devices(args, env):
    path = CAPTURE_DIR / "devices-{}.jsonl".format(stamp())
    recorder = Recorder(path)
    try:
        async with aiohttp.ClientSession() as http:
            flowq = FlowQ(http, env["FLOWQ_EMAIL"], env["FLOWQ_PASSWORD"], recorder)
            await flowq.login()
            raw = await flowq.devices_raw()
            recorder.write("rest_devices", raw)
            devices = device_list(raw)
            say("{} S1+ device(s):".format(len(devices)))
            for device in devices:
                print("  " + summarize_device(device))
                print("    full id: {}".format(device.get("id")))
                print("    fields: {}".format(", ".join(sorted(device.keys()))))
            if not devices: print("  raw response: {}".format(json.dumps(redact(raw))[:500]))
    finally:
        recorder.close()
    say("Saved to {}".format(path))


class Capture:
    def __init__(self, args, env):
        self.args = args
        self.env = env
        self.device_id = env.get("FLOWQ_DEVICE_ID") or None
        label = "".join(c if c.isalnum() or c in "-_" else "-" for c in args.label)
        self.path = CAPTURE_DIR / "{}-{}.jsonl".format(label, stamp())
        self.recorder = Recorder(self.path)
        self.deadline = time.monotonic() + args.minutes * 60 if args.minutes else None
        self.last_poll_summary = None
        self.frame_count = 0

    def expired(self):
        return self.deadline is not None and time.monotonic() >= self.deadline

    def on_stdin(self):
        line = sys.stdin.readline()
        if line == "":
            asyncio.get_running_loop().remove_reader(sys.stdin)
        elif line.strip():
            self.recorder.write("note", text=line.strip())
            say("note recorded: {}".format(line.strip()))

    async def poll_rest(self, flowq, reason):
        try:
            raw = await flowq.devices_raw()
            self.recorder.write("rest_devices", raw, reason=reason)
            summary = " | ".join(summarize_device(d, self.device_id) for d in device_list(raw))
            if summary != self.last_poll_summary or reason != "poll":
                say("REST ({}): {}".format(reason, summary or "no devices"))
            self.last_poll_summary = summary
        except (FlowQError, aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
            self.recorder.write("rest_error", error=str(e), reason=reason)
            say("REST error ({}): {}".format(reason, e))

    async def pinger(self, ws):
        while True:
            payload = {"type": "ping"}
            await ws.send_str(json.dumps(payload))
            self.recorder.write("ws_out", payload)
            await asyncio.sleep(PING_INTERVAL)

    async def poller(self, flowq):
        while True:
            await asyncio.sleep(self.args.poll_interval)
            await self.poll_rest(flowq, "poll")

    async def read_until_reconnect(self, ws, flowq):
        """Read frames; return when the socket closes, the run ends or a token refresh is due."""
        result = None
        while result is None:
            if self.expired(): result = "time limit reached"
            elif not self.args.no_refresh and flowq.token_age() >= self.args.refresh_after: result = "token refresh due"
            else:
                try:
                    msg = await ws.receive(timeout=1.0)
                except asyncio.TimeoutError:
                    msg = None
                if msg is not None: result = self.handle_ws_message(ws, msg)
        return result

    def handle_ws_message(self, ws, msg):
        """Record one WS message; return a reason string if the socket is done."""
        result = None
        if msg.type == aiohttp.WSMsgType.TEXT:
            self.frame_count += 1
            try:
                message = json.loads(msg.data)
                self.recorder.write("ws_in", message)
                say(summarize_frame(message))
            except ValueError:
                self.recorder.write("ws_in_text", text=msg.data[:2000])
                say("non-JSON frame: {}".format(msg.data[:200]))
        elif msg.type == aiohttp.WSMsgType.BINARY:
            self.recorder.write("ws_in_binary", size=len(msg.data), hex=msg.data[:256].hex())
            say("binary frame ({} bytes)".format(len(msg.data)))
        elif msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED):
            result = "closed by server (code={}, extra={})".format(ws.close_code, msg.extra)
        elif msg.type == aiohttp.WSMsgType.ERROR:
            result = "ws error: {}".format(ws.exception())
        return result

    async def run(self):
        loop = asyncio.get_running_loop()
        if sys.stdin.isatty(): loop.add_reader(sys.stdin, self.on_stdin)
        self.recorder.write(
            "session_start",
            label=self.args.label,
            refresh_after=None if self.args.no_refresh else self.args.refresh_after,
            poll_interval=self.args.poll_interval,
            minutes=self.args.minutes,
            device_id_configured=bool(self.device_id),
        )
        say("Capturing to {}".format(self.path))
        say("Type a note + Enter to annotate. Ctrl+C to stop.")
        backoff = BACKOFF_MIN
        async with aiohttp.ClientSession() as http:
            flowq = FlowQ(http, self.env["FLOWQ_EMAIL"], self.env["FLOWQ_PASSWORD"], self.recorder)
            while not self.expired():
                reason = None
                connected_at = None
                try:
                    if flowq.access_token is None: await flowq.login()
                    elif not self.args.no_refresh and flowq.token_age() >= self.args.refresh_after: await flowq.refresh()
                    token = await flowq.ws_token()
                    say("Connecting websocket...")
                    async with http.ws_connect(WS_URL, params={"token": token}, autoping=True) as ws:
                        connected_at = time.monotonic()
                        self.recorder.write("ws_connected")
                        say("Websocket connected.")
                        backoff = BACKOFF_MIN
                        await self.poll_rest(flowq, "resync")
                        tasks = [asyncio.create_task(self.pinger(ws)), asyncio.create_task(self.poller(flowq))]
                        try:
                            reason = await self.read_until_reconnect(ws, flowq)
                        finally:
                            for task in tasks: task.cancel()
                            await asyncio.gather(*tasks, return_exceptions=True)
                except (FlowQError, aiohttp.ClientError, asyncio.TimeoutError, KeyError, ValueError) as e:
                    reason = "error: {}".format(e)
                uptime = round(time.monotonic() - connected_at, 1) if connected_at else None
                self.recorder.write("ws_disconnected", reason=reason, connected_seconds=uptime)
                say("Websocket ended: {} (connected {} s)".format(reason, uptime))
                if not self.expired() and reason != "token refresh due":
                    say("Reconnecting in {} s".format(backoff))
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, BACKOFF_MAX)

    def close(self):
        self.recorder.write("session_end", frames=self.frame_count)
        self.recorder.close()
        say("Saved {} frame(s) to {}".format(self.frame_count, self.path))


def parse_args():
    parser = argparse.ArgumentParser(description="Record FlowQ S1+ traffic (Phase 0 probe).")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("devices", help="log in, list S1+ devices and their fields")
    cap = sub.add_parser("capture", help="record websocket + REST traffic to dev/captures/")
    cap.add_argument("--label", required=True, help="scenario name, used in the file name")
    cap.add_argument("--minutes", type=float, default=None, help="stop after N minutes (default: until Ctrl+C)")
    cap.add_argument("--poll-interval", type=float, default=DEFAULT_POLL_INTERVAL, help="REST poll seconds (default 30)")
    cap.add_argument(
        "--refresh-after", type=float, default=DEFAULT_REFRESH_AFTER,
        help="seconds before refreshing the access token and reconnecting (default 3000)",
    )
    cap.add_argument("--no-refresh", action="store_true", help="never refresh: see what happens when the token expires")
    return parser.parse_args()


def main():
    args = parse_args()
    env = load_env()
    missing = [key for key in ("FLOWQ_EMAIL", "FLOWQ_PASSWORD") if not env.get(key)]
    if missing:
        print("Missing {} (set them in {} or the environment).".format(", ".join(missing), DEV_DIR / ".env"))
        sys.exit(2)
    if args.command == "devices":
        try:
            asyncio.run(cmd_devices(args, env))
        except KeyboardInterrupt:
            pass
    else:
        capture = Capture(args, env)
        try:
            asyncio.run(capture.run())
        except KeyboardInterrupt:
            pass
        finally:
            capture.close()


if __name__ == "__main__":
    main()
