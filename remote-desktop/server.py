"""Private remote desktop: run this on the computer you want to control,
then open the printed address on your phone or another computer."""
from __future__ import annotations

import argparse
import asyncio
import ipaddress
import json
import math
import os
import platform
import secrets
import shutil
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import WSMsgType, web

import desktop

STATIC = Path(__file__).resolve().parent / "static"
PASSWORD_FILE = Path.home() / ".remote-desktop" / "password"
COOKIE = "remote_session"
SESSION_SECONDS = 12 * 3600
MAX_FAILURES = 5
LOCK_SECONDS = 60
FRAMES_IN_FLIGHT = 2
MODS = ("ctrl", "alt", "shift", "meta")


# --- Password and sessions -------------------------------------------------

def load_password(renew: bool = False) -> str:
    if not renew and PASSWORD_FILE.exists():
        saved = PASSWORD_FILE.read_text().strip()
        if saved:
            return saved
    # No look-alikes such as 0/o or 1/l, since this gets typed on phones.
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    password = "-".join(
        "".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(3)
    )
    PASSWORD_FILE.parent.mkdir(mode=0o700, exist_ok=True)
    PASSWORD_FILE.unlink(missing_ok=True)
    fd = os.open(PASSWORD_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(password + "\n")
    return password


class Auth:
    def __init__(self, password: str) -> None:
        self.password = password
        self.sessions: dict[str, float] = {}
        self.failures: dict[str, list[float]] = {}

    def locked(self, ip: str) -> bool:
        cutoff = time.monotonic() - LOCK_SECONDS
        recent = [t for t in self.failures.get(ip, []) if t > cutoff]
        if recent:
            self.failures[ip] = recent
        else:
            self.failures.pop(ip, None)
        return len(recent) >= MAX_FAILURES

    def login(self, ip: str, password: str) -> str | None:
        if not secrets.compare_digest(password.strip().encode(), self.password.encode()):
            self.failures.setdefault(ip, []).append(time.monotonic())
            return None
        self.failures.pop(ip, None)
        token = secrets.token_urlsafe(32)
        self.sessions[token] = time.monotonic() + SESSION_SECONDS
        return token

    def valid(self, token: str | None) -> bool:
        expires = self.sessions.get(token or "")
        if expires is None:
            return False
        if expires < time.monotonic():
            del self.sessions[token]
            return False
        return True


def same_origin(request: web.Request) -> bool:
    """Stops other websites open in the same browser from talking to us."""
    origin = request.headers.get("Origin")
    return origin is not None and urlsplit(origin).netloc == request.host


AUTH = web.AppKey("auth", Auth)
INPUT = web.AppKey("input", object)
VIEW_ONLY = web.AppKey("view_only", bool)
SOCKETS = web.AppKey("sockets", dict)


async def index(_request: web.Request) -> web.FileResponse:
    return web.FileResponse(STATIC / "index.html")


async def session(request: web.Request) -> web.Response:
    ok = request.app[AUTH].valid(request.cookies.get(COOKIE))
    return web.json_response({"ok": ok})


async def login(request: web.Request) -> web.Response:
    auth, ip = request.app[AUTH], request.remote or "?"
    if not same_origin(request):
        raise web.HTTPForbidden()
    if auth.locked(ip):
        return web.json_response(
            {"error": "Too many wrong tries. Wait a minute."}, status=429
        )
    try:
        password = (await request.json())["password"]
    except (ValueError, KeyError, TypeError):
        raise web.HTTPBadRequest()
    token = auth.login(ip, password) if isinstance(password, str) else None
    if token is None:
        print(f"  Wrong password from {ip}")
        return web.json_response({"error": "Wrong password."}, status=401)
    response = web.json_response({"ok": True})
    response.set_cookie(
        COOKIE, token, max_age=SESSION_SECONDS, httponly=True, samesite="Strict",
        secure=request.secure,
    )
    return response


async def logout(request: web.Request) -> web.Response:
    if not same_origin(request):
        raise web.HTTPForbidden()
    token = request.cookies.get(COOKIE)
    request.app[AUTH].sessions.pop(token or "", None)
    for ws, owner in list(request.app[SOCKETS].items()):
        if owner == token:
            await ws.close()
    response = web.json_response({"ok": True})
    response.del_cookie(COOKIE)
    return response


# --- The live connection ---------------------------------------------------

class Viewer:
    """One connected browser: streams the screen out, plays input back in."""

    def __init__(self, ws: web.WebSocketResponse, controller, view_only: bool) -> None:
        self.ws = ws
        self.input = controller
        self.view_only = view_only
        self.preset = "balanced"
        self.monitor = 0
        self.geometry: dict | None = None
        self.slots = asyncio.Semaphore(FRAMES_IN_FLIGHT)
        self.unacked = 0
        self.held: dict[str, list[str]] = {}
        self.refresh = False
        self.busy_until = 0.0

    # Screen -> browser

    async def stream(self) -> None:
        loop = asyncio.get_running_loop()
        pool = ThreadPoolExecutor(max_workers=1)
        grabber = None
        described = None
        cursor = None
        failures = 0
        try:
            grabber = await loop.run_in_executor(pool, desktop.ScreenGrabber)
            while not self.ws.closed:
                started = loop.time()
                # Wait until the browser has drawn earlier frames. On a slow
                # connection this lowers the frame rate instead of adding lag.
                await self.slots.acquire()
                if self.refresh:
                    self.refresh = False
                    grabber.reset()
                try:
                    self.geometry, data = await loop.run_in_executor(
                        pool, grabber.frame, self.monitor, self.preset
                    )
                    failures = 0
                except Exception as error:  # e.g. the screen is locked or changing
                    self.slots.release()
                    failures += 1
                    if failures == 3:
                        print(f"  Can't capture the screen: {error}")
                        await self.ws.send_json(
                            {"t": "error", "message": "The screen can't be captured right now."}
                        )
                    grabber.opened = 0
                    await asyncio.sleep(1)
                    continue

                screens = [[m["width"], m["height"]] for m in grabber.monitors()]
                if screens != described:
                    described = screens
                    self.monitor = min(self.monitor, len(screens) - 1)
                    await self.ws.send_json({
                        "t": "hello", "os": desktop.OS, "name": platform.node(),
                        "screens": screens, "viewOnly": self.view_only,
                    })
                position = self.cursor()
                if position != cursor:
                    cursor = position
                    await self.ws.send_json({"t": "cursor", "p": cursor})
                if data is None:
                    self.slots.release()
                else:
                    self.unacked += 1
                    self.busy_until = loop.time() + 2
                    await self.ws.send_bytes(data)

                fps = desktop.PRESETS[self.preset][2] if loop.time() < self.busy_until else 6
                await asyncio.sleep(max(0.005, 1 / fps - (loop.time() - started)))
        except ConnectionError:
            pass  # the browser left; receive() notices too
        finally:
            if grabber is not None:
                pool.submit(grabber.close)
            pool.shutdown(wait=False)

    def cursor(self) -> list[float] | None:
        position = self.input.position()
        g = self.geometry
        if position is None or g is None:
            return None
        x = (position[0] - g["left"]) / g["width"]
        y = (position[1] - g["top"]) / g["height"]
        return [round(x, 5), round(y, 5)] if 0 <= x <= 1 and 0 <= y <= 1 else None

    # Browser -> mouse and keyboard

    async def receive(self) -> None:
        async for message in self.ws:
            if message.type != WSMsgType.TEXT:
                continue
            try:
                await self.handle(json.loads(message.data))
            except (ValueError, KeyError, TypeError, AttributeError) as error:
                print(f"  Ignored a bad message: {error!r}")

    async def handle(self, m: dict) -> None:
        kind = m["t"]
        if kind == "ack":
            if self.unacked:
                self.unacked -= 1
                self.slots.release()
            return
        if kind == "view":
            if m["preset"] in desktop.PRESETS:
                self.preset = m["preset"]
            self.monitor = max(0, int(m["screen"]))
            self.refresh = True
            self.busy_until = asyncio.get_running_loop().time() + 2
            return
        if self.view_only:
            return

        self.busy_until = asyncio.get_running_loop().time() + 2
        mods = [x for x in MODS if x in m.get("m", ())]
        if kind == "move":
            self.move(m)
        elif kind == "down" and m["b"] not in self.held:
            self.move(m)
            self.input.button_down(m["b"], min(3, max(1, int(m.get("n", 1)))), mods)
            self.held[m["b"]] = mods
        elif kind == "up" and m["b"] in self.held:
            self.move(m)
            self.input.button_up(m["b"], self.held.pop(m["b"]))
        elif kind == "scroll":
            self.input.scroll(number(m["dx"], -50, 50), number(m["dy"], -50, 50))
        elif kind == "key":
            self.input.key(str(m["k"]), mods)
        elif kind == "text":
            # In small pieces: apps drop characters when flooded.
            text = str(m["s"]).replace("\r\n", "\n")
            for i in range(0, len(text), 20):
                self.input.text(text[i:i + 20])
                await asyncio.sleep(0.01)

    def move(self, m: dict) -> None:
        g = self.geometry
        if g is None:
            return  # nothing captured yet, so there is nowhere to point at
        self.input.move(
            g["left"] + round(number(m["x"], 0, 1) * (g["width"] - 1)),
            g["top"] + round(number(m["y"], 0, 1) * (g["height"] - 1)),
        )

    def release_all(self) -> None:
        """Never leave a button held down when the connection drops mid-drag."""
        for button, mods in self.held.items():
            self.input.button_up(button, mods)
        self.held.clear()


def number(value, low: float, high: float) -> float:
    value = float(value)
    if not math.isfinite(value):
        raise ValueError("not a finite number")
    return min(high, max(low, value))


async def socket_handler(request: web.Request) -> web.WebSocketResponse:
    app = request.app
    token = request.cookies.get(COOKIE)
    if not same_origin(request):
        raise web.HTTPForbidden()
    if not app[AUTH].valid(token):
        raise web.HTTPUnauthorized()

    # compress=False: JPEG doesn't get any smaller, it would only cost time.
    ws = web.WebSocketResponse(heartbeat=20, compress=False, max_msg_size=256 * 1024)
    await ws.prepare(request)
    app[SOCKETS][ws] = token
    print(f"  Connected: {request.remote}")
    viewer = Viewer(ws, app[INPUT], app[VIEW_ONLY])
    stream = asyncio.create_task(viewer.stream())
    try:
        await viewer.receive()
    finally:
        stream.cancel()
        viewer.release_all()
        app[SOCKETS].pop(ws, None)
        print(f"  Disconnected: {request.remote}")
    return ws


async def add_headers(_request: web.Request, response: web.StreamResponse) -> None:
    response.headers.update({
        "Content-Security-Policy": "default-src 'self'; img-src 'self' blob: data:; "
                                   "frame-ancestors 'none'; base-uri 'none'",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Cache-Control": "no-cache",
    })


async def close_sockets(app: web.Application) -> None:
    for ws in list(app[SOCKETS]):
        await ws.close()


def build_app(password: str, controller, view_only: bool = False) -> web.Application:
    app = web.Application(client_max_size=4096)
    app[AUTH] = Auth(password)
    app[INPUT] = controller
    app[VIEW_ONLY] = view_only
    app[SOCKETS] = {}
    app.add_routes([
        web.get("/", index),
        web.get("/api/session", session),
        web.post("/api/login", login),
        web.post("/api/logout", logout),
        web.get("/ws", socket_handler),
        web.static("/static", STATIC),
    ])
    app.on_response_prepare.append(add_headers)
    app.on_shutdown.append(close_sockets)
    return app


# --- Start-up --------------------------------------------------------------

def address_towards(target: str) -> str | None:
    """This computer's own address on the route to target. Sends nothing."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect((target, 9))
            return s.getsockname()[0]
        except OSError:
            return None


def tailscale_address(default: str | None) -> str | None:
    if shutil.which("tailscale"):
        try:
            result = subprocess.run(
                ["tailscale", "ip", "-4"], capture_output=True, text=True, timeout=5
            )
            if result.returncode == 0 and result.stdout.strip():
                return result.stdout.split()[0]
        except (OSError, subprocess.TimeoutExpired):
            pass
    # The Mac app has no command line tool by default. Ask which of our
    # addresses leads to Tailscale's own DNS address instead.
    address = address_towards("100.100.100.100")
    if address and address != default:
        if ipaddress.ip_address(address) in ipaddress.ip_network("100.64.0.0/10"):
            return address
    return None


def show_qr(url: str) -> None:
    import qrcode

    qr = qrcode.QRCode(border=2)
    qr.add_data(url)
    qr.print_ascii(invert=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--lan", action="store_true",
                        help="also allow devices on the same Wi-Fi (not encrypted)")
    parser.add_argument("--view-only", action="store_true",
                        help="show the screen but ignore mouse and keyboard")
    parser.add_argument("--new-password", action="store_true",
                        help="replace the saved password")
    parser.add_argument("--allow-sleep", action="store_true",
                        help="don't keep the computer awake")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

    missing = desktop.request_permissions()
    if missing:
        print("\nmacOS has to allow this first. Open System Settings > Privacy & Security")
        print("and switch on your terminal app (e.g. Terminal) under:")
        for name in missing:
            print(f"  - {name}")
        sys.exit("Then quit the terminal app completely (Cmd+Q) and start this again.")

    default = address_towards("8.8.8.8")
    tailscale = tailscale_address(default)
    lan = args.lan
    if not tailscale and not lan and sys.stdin.isatty():
        print("\nTailscale isn't running, so only this computer could open the page.")
        lan = input("Allow devices on this Wi-Fi instead? Only at home! [y/N] ").strip().lower() in ("y", "yes", "j", "ja")

    hosts = ["127.0.0.1"]
    if tailscale:
        hosts.append(tailscale)
    if lan and default and default not in hosts:
        hosts.append(default)

    password = load_password(args.new_password)
    controller = desktop.InputController()
    if not args.allow_sleep:
        desktop.keep_awake()

    url = f"http://{hosts[1] if len(hosts) > 1 else 'localhost'}:{args.port}"
    print("\nRemote desktop is running.\n")
    if len(hosts) > 1:
        # The part after # stays in the browser; it's never sent in a request.
        show_qr(f"{url}/#{password}")
        print("  Scan this with your phone, or open:")
    print(f"  Address:  {url}")
    print(f"  Password: {password}")
    if lan and not tailscale:
        print("\n  Wi-Fi mode is not encrypted. Use it only on a network you trust.")
    print("\n  Ctrl+C stops it and disconnects everyone.\n")

    app = build_app(password, controller, args.view_only)
    try:
        web.run_app(app, host=hosts, port=args.port, print=None, access_log=None,
                    shutdown_timeout=1)
    except OSError as error:
        sys.exit(f"Can't start on port {args.port}: {error}\nIs it already running? "
                 "Otherwise try another one with --port 8800")


if __name__ == "__main__":
    main()
