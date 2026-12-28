import os
import asyncio
import hashlib
import hmac
import io
import time
import unittest
from contextlib import redirect_stderr
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import urlencode

from aiohttp.test_utils import make_mocked_request

from web import app


class Access(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.site = app.Site("desk.example.org", "synthetic", 42)
        self.now = int(time.time())
        self.cookie = self.site.sign(self.now + 60)

    def data(self, age=0, owner=42):
        fields = dict(auth_date=str(self.now - age), user='{"id":%d}' % owner)
        key = hmac.new(b"WebAppData", b"synthetic", hashlib.sha256).digest()
        check = "auth_date={auth_date}\nuser={user}".format(**fields)
        return urlencode({
            **fields, "hash": hmac.new(key, check.encode(), hashlib.sha256).hexdigest()
        })

    def request(self, cookie="", origin="https://desk.example.org", ws=False):
        headers = {"Origin": origin}
        if cookie:
            headers["Cookie"] = f"{app.COOKIE}={cookie}"
        if ws:
            headers["Upgrade"] = "websocket"
        return make_mocked_request("GET", "/api/websockets" if ws else "/", headers=headers)

    async def test_owner_cookie(self):
        req = SimpleNamespace(headers=self.request().headers, text=AsyncMock(return_value=self.data()))
        response = await self.site.login(req)
        cookie = response.cookies[app.COOKIE]
        self.assertTrue(cookie["secure"] and cookie["httponly"])
        self.assertEqual(cookie["samesite"], "None")
        self.assertGreater(self.site.expiry(cookie.value), self.now)

    async def test_login_origins(self):
        req = make_mocked_request("POST", "/auth", headers=[
            ("Origin", self.site.origin), ("Origin", "https://other.invalid")
        ])
        with patch.object(req, "text", AsyncMock(return_value=self.data())):
            self.assertEqual((await self.site.login(req)).status, 403)

    async def test_http_origin(self):
        with patch("web.app.aiohttp.ClientSession", side_effect=AssertionError("reached desktop")):
            response = await self.site.proxy(self.request(self.cookie, "https://other.invalid"))
            self.assertEqual(response.status, 403)

    def test_forged_hash(self):
        self.assertFalse(self.site.verify(self.data() + "0"))

    def test_old(self):
        self.assertFalse(self.site.verify(self.data(301)))

    def test_future(self):
        self.assertFalse(self.site.verify(self.data(-60)))

    def test_stranger(self):
        self.assertFalse(self.site.verify(self.data(owner=43)))

    def test_duplicate(self):
        self.assertFalse(self.site.verify(self.data() + "&user=42"))

    async def test_no_cookie(self):
        for ws in (False, True):
            self.assertEqual((await self.site.proxy(self.request(ws=ws))).status, 401)

    async def test_changed_cookie(self):
        self.assertEqual((await self.site.proxy(self.request(self.cookie + "f"))).status, 401)

    async def test_expired(self):
        self.assertEqual((await self.site.proxy(self.request(self.site.sign(self.now)))).status, 401)

    async def test_foreign_origin(self):
        for origin in ("", "null", self.site.origin + ".invalid"):
            self.assertEqual((await self.site.proxy(self.request(self.cookie, origin, True))).status, 403)

    async def test_stream_end(self):
        class Idle:
            def __aiter__(self):
                return self

            async def __anext__(self):
                await asyncio.Event().wait()

        front, back = Idle(), Idle()
        front.close, back.close = AsyncMock(), AsyncMock()
        await asyncio.wait_for(app.bridge(front, back, time.time() + .03), 1)
        front.close.assert_awaited_once()
        back.close.assert_awaited_once()

    async def test_logs(self):
        capture = io.StringIO()
        with redirect_stderr(capture), patch.object(self.site, "api", AsyncMock(
                side_effect=ValueError("synthetic " + self.cookie))):
            self.assertFalse(await self.site.menu())
        self.assertTrue(capture.getvalue())
        self.assertNotIn("synthetic", capture.getvalue())
        self.assertNotIn(self.cookie, capture.getvalue())

    def test_start(self):
        self.assertIn("reply_markup", self.site.answer(42))
        self.assertNotIn("reply_markup", self.site.answer(43))

    async def test_invalid_upgrade(self):
        with patch("web.app.aiohttp.ClientSession") as session:
            session.return_value.__aenter__.return_value.ws_connect = MagicMock(side_effect=AssertionError("upstream"))
            response = await self.site.proxy(self.request(self.cookie, ws=True))
            self.assertEqual(response.status, 400)
            session.return_value.__aenter__.return_value.ws_connect.assert_not_called()

    async def test_retry_after(self):
        with patch("web.app.aiohttp.ClientSession") as session, patch("asyncio.sleep", new_callable=AsyncMock) as sleep:
            client = session.return_value.__aenter__.return_value
            client.post = MagicMock()
            response = client.post.return_value.__aenter__.return_value
            response.json.side_effect = [
                {"ok": False, "error_code": 429, "parameters": {"retry_after": 17}},
                {"ok": True, "result": []},
            ]
            self.assertEqual(await self.site.api("getUpdates"), [])
            sleep.assert_awaited_once_with(17)

    @unittest.skipIf(os.getenv("NO_SOCKETS") == "1", "requires loopback")
    async def test_passthrough(self):
        from aiohttp.test_utils import TestServer

        seen = []

        async def desktop(req):
            seen.append((req.raw_path, req.headers.get("Cookie")))
            if "Upgrade" in req.headers:
                ws = app.web.WebSocketResponse()
                await ws.prepare(req)
                await ws.send_str(await ws.receive_str())
                await ws.close()
                return ws
            return app.web.Response(text="desktop")

        upstream, gateway = app.web.Application(), app.web.Application()
        upstream.router.add_get("/{path:.*}", desktop)
        gateway.router.add_get("/{path:.*}", self.site.proxy)
        headers = {"Cookie": f"{app.COOKIE}={self.cookie}", "Origin": self.site.origin}
        async with TestServer(upstream) as back, TestServer(gateway) as front:
            with patch.object(app, "UPSTREAM", str(back.make_url("/")).rstrip("/")):
                async with app.aiohttp.ClientSession(headers=headers) as client:
                    base = str(front.make_url("/")).rstrip("/")
                    async with client.get(base + "//host/file?q=1") as resp:
                        self.assertEqual(await resp.text(), "desktop")
                    async with client.ws_connect(base + "//host/ws") as ws:
                        await ws.send_str("hello")
                        self.assertEqual(await asyncio.wait_for(ws.receive_str(), 2), "hello")
        self.assertEqual(seen, [("//host/file?q=1", None), ("//host/ws", None)])

    async def test_double_slash(self):
        req = make_mocked_request("GET", "//host/file?q=1", headers={"Cookie": f"{app.COOKIE}={self.cookie}"})
        with patch("web.app.aiohttp.ClientSession") as session:
            client = session.return_value.__aenter__.return_value
            client.get = MagicMock()
            client.get.return_value.__aenter__.return_value.status = 404
            await self.site.proxy(req)
            self.assertEqual(client.get.call_args.args[0], app.UPSTREAM + "//host/file?q=1")

    async def test_handshake_deadline(self):
        req = make_mocked_request("GET", "/ws", headers={
            "Cookie": f"{app.COOKIE}={self.cookie}", "Origin": self.site.origin,
            "Upgrade": "websocket", "Connection": "Upgrade", "Sec-WebSocket-Version": "13",
            "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
        })
        with patch("web.app.aiohttp.ClientSession") as session, patch.object(
            self.site, "expiry", return_value=time.time() + .05
        ):
            client = session.return_value.__aenter__.return_value
            client.ws_connect = AsyncMock()
            async def stall(*args, **kwargs):
                await asyncio.Event().wait()
            client.ws_connect.side_effect = stall
            with self.assertRaises(TimeoutError):
                async with asyncio.timeout(1) as outer:
                    await self.site.proxy(req)
            self.assertFalse(outer.expired())
