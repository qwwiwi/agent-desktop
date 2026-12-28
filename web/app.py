"""One Telegram owner, one local Selkies desktop."""
import asyncio
import hmac
import json
import logging
import os
import sys
import time
from pathlib import Path
from urllib.parse import parse_qsl

import aiohttp
from aiohttp import web

COOKIE = "__Host-desk"
LIFE = 3600
UPSTREAM = "http://127.0.0.1:3200"


async def forward(source, target):
    async for msg in source:
        if msg.type == aiohttp.WSMsgType.TEXT:
            await target.send_str(msg.data)
        elif msg.type == aiohttp.WSMsgType.BINARY:
            await target.send_bytes(msg.data)
        else:
            break


async def bridge(front, back, end):
    tasks = [asyncio.create_task(forward(a, b)) for a, b in ((front, back), (back, front))]
    try:
        await asyncio.wait(tasks, timeout=max(0, end - time.time()), return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.gather(front.close(), back.close(), return_exceptions=True)


class Site:
    def __init__(self, domain, token, owner):
        self.origin = "https://" + domain
        self.token = token
        self.owner = owner
        self.telegram = hmac.digest(b"WebAppData", token.encode(), "sha256")
        self.key = hmac.digest(token.encode(), f"session:{domain}:{owner}".encode(), "sha256")

    def verify(self, raw):
        try:
            pairs = parse_qsl(raw, strict_parsing=True, keep_blank_values=True, max_num_fields=32)
            fields = dict(pairs)
            if len(fields) != len(pairs):
                return False
            signature = fields.pop("hash")
            check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
            expected = hmac.digest(self.telegram, check.encode(), "sha256").hex()
            if not hmac.compare_digest(expected, signature):
                return False
            age = int(time.time()) - int(fields["auth_date"])
            uid = json.loads(fields["user"])["id"]
            return 0 <= age <= 300 and type(uid) is int and uid == self.owner
        except (ValueError, KeyError, TypeError, RecursionError):
            return False

    def sign(self, end):
        return f"{end}." + hmac.digest(self.key, str(end).encode(), "sha256").hex()

    def expiry(self, value):
        try:
            end = int(value.partition(".")[0])
            if hmac.compare_digest(self.sign(end), value):
                return end
        except (ValueError, TypeError):
            pass
        return 0

    async def login(self, req):
        if req.headers.getall("Origin", []) != [self.origin] or not self.verify(await req.text()):
            return web.Response(status=403)
        response = web.Response(status=204)
        response.set_cookie(COOKIE, self.sign(int(time.time()) + LIFE), path="/",
                            max_age=LIFE, httponly=True, secure=True, samesite="None")
        return response

    async def proxy(self, req):
        end = self.expiry(req.cookies.get(COOKIE, ""))
        if end <= time.time():
            return web.Response(status=401)
        ws = "Upgrade" in req.headers
        if (ws or "Origin" in req.headers) and req.headers.getall("Origin", []) != [self.origin]:
            return web.Response(status=403)
        if "Service-Worker" in req.headers or req.headers.get("Sec-Fetch-Site") == "cross-site":
            return web.Response(status=403)
        # Fixed authority. Never forward cookies, client headers or redirects.
        # URL parsing can interpret the first path segment of //host/... as an authority.
        path = req.raw_path if req.raw_path.startswith("//") else req.rel_url.path_qs
        url = UPSTREAM + path
        async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as client:
            if ws:
                protocols = tuple(p.strip() for p in req.headers.get("Sec-WebSocket-Protocol", "").split(",") if p.strip())
                if not web.WebSocketResponse(protocols=protocols).can_prepare(req).ok:
                    return web.Response(status=400)
                async with asyncio.timeout(min(30, end - time.time())):
                    back = await client.ws_connect(url, origin=self.origin, protocols=protocols,
                                                   max_msg_size=16777216, heartbeat=30)
                try:
                    if end <= time.time():
                        return web.Response(status=401)
                    front = web.WebSocketResponse(protocols=[back.protocol] if back.protocol else (),
                                                   heartbeat=30, compress=False)
                    async with asyncio.timeout(min(30, end - time.time())):
                        await front.prepare(req)
                    await bridge(front, back, end)
                    return front
                finally:
                    await back.close()
            async with asyncio.timeout(min(30, end - time.time())):
                headers = {"Host": self.origin.removeprefix("https://"), "X-Forwarded-Proto": "https"}
                async with client.get(url, headers=headers, allow_redirects=False) as upstream:
                    if upstream.status != 200:
                        return web.Response(status=404 if upstream.status == 404 else 502)
                    return web.Response(body=await upstream.read(), headers={
                        "Content-Type": upstream.headers.get("Content-Type", "application/octet-stream"),
                        "Content-Security-Policy": "frame-ancestors 'self' https://web.telegram.org",
                    })

    async def api(self, method, **body):
        url = f"https://api.telegram.org/bot{self.token}/{method}"
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=45)) as client:
            while True:
                async with client.post(url, json=body, allow_redirects=False) as response:
                    data = await response.json()
                if data["ok"]:
                    return data["result"]
                delay = data.get("parameters", {}).get("retry_after")
                if data.get("error_code") != 429 or type(delay) is not int or delay <= 0:
                    raise ValueError()
                await asyncio.sleep(delay)

    @property
    def button(self):
        return {"text": "Открыть стол", "web_app": {"url": self.origin + "/app"}}

    async def menu(self):
        try:
            await self.api("deleteWebhook")
            await self.api("setChatMenuButton", menu_button={"type": "web_app", **self.button})
            return True
        except Exception:
            print("Не удалось настроить меню Telegram. Проверьте токен и сеть.", file=sys.stderr)
            return False

    def answer(self, uid):
        if uid != self.owner:
            return {"text": "Доступ только для владельца."}
        return {"text": "Ваш рабочий стол", "reply_markup": {"inline_keyboard": [[self.button]]}}

    async def poll(self):
        offset = 0
        while True:
            try:
                updates = await self.api("getUpdates", offset=offset, timeout=30, allowed_updates=["message"])
                for update in updates:
                    offset = update["update_id"] + 1
                    msg = update.get("message", {})
                    if msg.get("text", "").split()[:1] == ["/start"] and msg["chat"]["type"] == "private":
                        await self.api("sendMessage", chat_id=msg["chat"]["id"], **self.answer(msg["from"]["id"]))
            except Exception:
                print("Ошибка связи с Telegram. Повтор через 5 секунд.", file=sys.stderr)
                await asyncio.sleep(5)

    async def background(self, application):
        task = asyncio.create_task(self.poll())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def viewer(req):
    return web.Response(text=Path(__file__).with_name("viewer.html").read_text(), content_type="text/html",
                        headers={"Content-Security-Policy": "frame-ancestors https://web.telegram.org"})


@web.middleware
async def errors(req, handler):
    try:
        return await handler(req)
    except web.HTTPException as exc:
        return web.Response(status=exc.status)
    except Exception:
        return web.Response(status=502)


if __name__ == "__main__":
    # Library errors can contain request URLs including Bot API credentials.
    logging.disable(logging.CRITICAL)
    site = Site(os.environ["DOMAIN"], os.environ["BOT_TOKEN"], int(os.environ["OWNER_ID"]))
    if sys.argv[1:] == ["menu"]:
        sys.exit(0 if asyncio.run(site.menu()) else 1)
    app = web.Application(client_max_size=16384, middlewares=[errors])
    app.cleanup_ctx.append(site.background)
    app.router.add_get("/app", viewer)
    app.router.add_post("/auth", site.login)
    app.router.add_get("/{path:.*}", site.proxy)
    web.run_app(app, host="127.0.0.1", port=8080, access_log=None, print=None)
