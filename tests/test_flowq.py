"""FlowQClient against a fake local FlowQ (aiohttp test server): reconnects, resync, 498 refresh."""

import asyncio
import json

from aiohttp import web
import aiohttp

from infinityflow_flowq import FlowQClient


class FakeFlowQ:
    def __init__(self):
        self.calls = []
        self.ws_connections = 0
        self.expire_next_ws_token = False

    async def login(self, request):
        self.calls.append("login")
        return web.json_response({"access_token": "AT", "refresh_token": "RT"})

    async def refresh(self, request):
        self.calls.append("refresh")
        return web.json_response({"access_token": "AT2"})

    async def ws_token(self, request):
        self.calls.append("ws_token")
        if self.expire_next_ws_token:
            self.expire_next_ws_token = False
            return web.json_response({"error": "Access token is expired."}, status=498)
        return web.json_response({"token": "WST"})

    async def devices(self, request):
        self.calls.append("devices")
        return web.json_response([{"id": "dev-1", "state_a": "sleep", "state_b": "loaded", "online": True}])

    async def ws(self, request):
        self.ws_connections += 1
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        await socket.send_str(json.dumps({"resource": "State", "action": "update", "id": "dev-1",
                                          "patch": [{"state": "sleep"}, {"state": "unloaded"}]}))
        await socket.send_str("not json")
        # Like FlowQ's 300 s "Connection timeout", but immediately; the next token request expires.
        self.expire_next_ws_token = True
        await socket.close(message=b"Connection timeout")
        return socket


class Recorder:
    def __init__(self):
        self.log = []

    async def on_connected(self):
        self.log.append("connected")

    async def on_devices(self, devices, reason):
        self.log.append(("devices", reason, len(devices)))

    async def on_message(self, message):
        self.log.append(("message", message["patch"][1]["state"]))

    async def on_disconnected(self, reason):
        self.log.append(("disconnected", reason))


async def run_client(fake, until):
    app = web.Application()
    app.add_routes([
        web.post("/api/v1/identity/login", fake.login),
        web.post("/api/v1/identity/token/refresh", fake.refresh),
        web.get("/api/v1/identity/ws/token", fake.ws_token),
        web.get("/api/v1/s1plus/devices", fake.devices),
        web.get("/ws", fake.ws),
    ])
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    recorder = Recorder()
    try:
        async with aiohttp.ClientSession() as http:
            client = FlowQClient(http, "e", "p", api="http://127.0.0.1:{}/api".format(port),
                                 ws_url="ws://127.0.0.1:{}/ws".format(port), backoff_min=0.01, poll_interval=3600)
            task = asyncio.create_task(client.run(recorder))
            for _ in range(500):
                if until(fake, recorder): break
                await asyncio.sleep(0.01)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    finally:
        await runner.cleanup()
    return recorder


def test_reconnects_resyncs_and_refreshes_on_498():
    fake = FakeFlowQ()
    recorder = asyncio.run(run_client(fake, lambda f, r: f.ws_connections >= 2 and r.log.count("connected") >= 2))
    first = recorder.log[:4]
    assert first == ["connected", ("devices", "resync", 1), ("message", "unloaded"), first[3]]
    assert first[3][0] == "disconnected" and "closed by server" in first[3][1]
    # Second connection needed a token refresh after the 498, then resynced again.
    assert fake.calls[:3] == ["login", "ws_token", "devices"]
    assert "refresh" in fake.calls and fake.calls.count("login") == 1
    assert recorder.log.count(("devices", "resync", 1)) >= 2


def test_backs_off_when_login_fails():
    fake = FakeFlowQ()

    async def broken_login(request):
        fake.calls.append("login")
        return web.json_response({"error": "nope"}, status=500)

    fake.login = broken_login
    recorder = asyncio.run(run_client(fake, lambda f, r: f.calls.count("login") >= 3))
    assert all(entry[0] == "disconnected" and "error" in entry[1] for entry in recorder.log)
    assert "connected" not in recorder.log
