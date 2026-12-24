"""Checks the rules that keep strangers out. Run: python -m unittest"""
import asyncio
import json
import unittest
from unittest import mock

from aiohttp import WSServerHandshakeError
from aiohttp.test_utils import AioHTTPTestCase

import desktop
import server

PASSWORD = "abcd-efgh-jkmn"
MONITOR = {"left": 100, "top": 50, "width": 1001, "height": 501}


class FakeInput:
    def __init__(self):
        self.calls = []

    def position(self):
        return 100, 50

    def __getattr__(self, name):
        return lambda *args: self.calls.append((name, *args))


class FakeGrabber:
    opened = 0

    def monitors(self):
        return [MONITOR]

    def frame(self, index, preset):
        return MONITOR, b"frame"

    def reset(self):
        pass

    def close(self):
        pass


class ServerTest(AioHTTPTestCase):
    view_only = False

    async def get_application(self):
        patch = mock.patch.object(desktop, "ScreenGrabber", FakeGrabber)
        patch.start()
        self.addCleanup(patch.stop)
        self.input = FakeInput()
        return server.build_app(PASSWORD, self.input, self.view_only)

    @property
    def origin(self):
        return {"Origin": str(self.client.make_url("")).rstrip("/")}

    async def login(self, password=PASSWORD, headers=None):
        return await self.client.post(
            "/api/login", json={"password": password}, headers=headers or self.origin
        )

    async def assert_ws_refused(self, status, headers):
        with self.assertRaises(WSServerHandshakeError) as caught:
            await self.client.ws_connect("/ws", headers=headers)
        self.assertEqual(caught.exception.status, status)

    async def connect(self):
        await self.login()
        ws = await self.client.ws_connect("/ws", headers=self.origin)
        self.assertEqual((await ws.receive_json(timeout=5))["t"], "hello")
        return ws

    async def send_and_settle(self, ws, *messages):
        for message in messages:
            await ws.send_str(message if isinstance(message, str) else json.dumps(message))
        await asyncio.sleep(0.2)


class AccessTest(ServerTest):
    async def test_no_screen_without_login(self):
        await self.assert_ws_refused(401, self.origin)

    async def test_wrong_password(self):
        self.assertEqual((await self.login("wrong")).status, 401)
        await self.assert_ws_refused(401, self.origin)

    async def test_other_websites_are_refused(self):
        evil = {"Origin": "http://evil.example"}
        self.assertEqual((await self.login(headers=evil)).status, 403)
        await self.login()
        await self.assert_ws_refused(403, evil)
        await self.assert_ws_refused(403, {})

    async def test_locks_after_five_wrong_tries(self):
        for _ in range(server.MAX_FAILURES):
            await self.login("wrong")
        self.assertEqual((await self.login()).status, 429)

    async def test_cookie_is_hidden_from_scripts_and_other_sites(self):
        cookie = (await self.login()).headers["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)

    async def test_logout_cuts_the_connection(self):
        ws = await self.connect()
        await self.client.post("/api/logout", headers=self.origin)
        while not (await ws.receive(timeout=5)).type.name.startswith("CLOS"):
            pass
        await self.assert_ws_refused(401, self.origin)


class InputTest(ServerTest):
    async def test_positions_follow_the_monitor(self):
        ws = await self.connect()
        await asyncio.sleep(0.1)
        await self.send_and_settle(ws, {"t": "move", "x": 0.5, "y": 1}, {"t": "move", "x": 9, "y": -9})
        self.assertEqual(self.input.calls, [("move", 600, 550), ("move", 1100, 50)])

    async def test_dropped_connection_releases_the_button(self):
        ws = await self.connect()
        await self.send_and_settle(ws, {"t": "down", "b": "left", "x": 0, "y": 0, "m": ["shift"]})
        await ws.close()
        await asyncio.sleep(0.2)
        self.assertEqual(self.input.calls[-1], ("button_up", "left", ["shift"]))

    async def test_bad_messages_do_no_harm(self):
        ws = await self.connect()
        await self.send_and_settle(
            ws, "not json", "[]", "null", "{}", {"t": "scroll", "dx": "NaN", "dy": 0},
            {"t": "scroll", "dx": 0, "dy": 1},
        )
        self.assertEqual(self.input.calls, [("scroll", 0, 1)])


class ViewOnlyTest(ServerTest):
    view_only = True

    async def test_input_is_ignored(self):
        ws = await self.connect()
        await self.send_and_settle(ws, {"t": "key", "k": "a"}, {"t": "down", "b": "left", "x": 0, "y": 0})
        self.assertEqual(self.input.calls, [])


if __name__ == "__main__":
    unittest.main()
