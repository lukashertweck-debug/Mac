"""Everything that touches the real computer: screen, mouse, keyboard, sleep."""
from __future__ import annotations

import io
import math
import struct
import subprocess
import sys
import time

import mss
from PIL import Image, ImageChops

OS = {"darwin": "mac", "win32": "windows"}.get(sys.platform, "linux")

# name: (longest edge in px, JPEG quality, frames per second)
PRESETS = {
    "fast": (1280, 45, 24),
    "balanced": (1680, 62, 20),
    "sharp": (2880, 82, 12),
}
FRAME_HEADER = struct.Struct(">6H")  # screen w, h, then changed area x, y, w, h


class ScreenGrabber:
    """Captures one monitor and returns only what changed since the last frame.

    Each viewer has its own instance, always used from that viewer's one thread.
    """

    def __init__(self) -> None:
        self.sct = mss.MSS()
        self.opened = time.monotonic()
        self.reset()

    def reset(self) -> None:
        """Make the next frame a complete one."""
        self.last_raw = None
        self.last_img = None

    def close(self) -> None:
        self.sct.close()

    def monitors(self) -> list[dict]:
        return self.sct.monitors[1:]

    def _reopen_if_stale(self) -> None:
        # mss caches the monitor layout, so look again now and then to notice a
        # changed resolution or an unplugged screen.
        if time.monotonic() - self.opened > 5:
            self.sct.close()
            self.sct = mss.MSS()
            self.opened = time.monotonic()

    def frame(self, index: int, preset: str) -> tuple[dict, bytes | None]:
        """Return (monitor geometry, frame bytes or None if nothing changed)."""
        self._reopen_if_stale()
        monitors = self.monitors()
        mon = monitors[index if index < len(monitors) else 0]
        edge, quality, _ = PRESETS[preset]

        if OS == "mac":
            # 0 = real Retina pixels; the default captures at half resolution.
            import mss.darwin as darwin

            nominal = darwin.kCGWindowImageNominalResolution
            opts = darwin.IMAGE_OPTIONS & ~nominal
            darwin.IMAGE_OPTIONS = opts if preset == "sharp" else opts | nominal

        shot = self.sct.grab(mon)
        raw = bytes(shot.bgra)
        if raw == self.last_raw:
            return mon, None
        self.last_raw = raw

        img = Image.frombytes("RGB", shot.size, raw, "raw", "BGRX")
        scale = edge / max(img.size)
        if scale < 1:
            size = (max(1, round(img.width * scale)), max(1, round(img.height * scale)))
            img = img.resize(size, Image.BILINEAR, reducing_gap=2.0)

        box = (0, 0, img.width, img.height)
        if self.last_img is not None and self.last_img.size == img.size:
            changed = ImageChops.difference(self.last_img, img).getbbox()
            if changed is None:
                return mon, None
            # Snap to JPEG's 16px blocks so patches don't leave visible seams.
            box = (
                changed[0] // 16 * 16,
                changed[1] // 16 * 16,
                min(img.width, -(-changed[2] // 16) * 16),
                min(img.height, -(-changed[3] // 16) * 16),
            )
        self.last_img = img

        out = io.BytesIO()
        img.crop(box).save(
            out, "JPEG", quality=quality, subsampling=0 if preset == "sharp" else 2
        )
        header = FRAME_HEADER.pack(
            img.width, img.height, box[0], box[1], box[2] - box[0], box[3] - box[1]
        )
        return mon, header + out.getvalue()


class InputController:
    """Moves the mouse and presses keys. Must be used from the main thread:
    macOS refuses some keyboard layout calls anywhere else."""

    def __init__(self) -> None:
        from pynput import keyboard, mouse

        self.mouse = mouse.Controller()
        self.keyboard = keyboard.Controller()
        self.buttons = {
            "left": mouse.Button.left,
            "right": mouse.Button.right,
            "middle": mouse.Button.middle,
        }
        K = keyboard.Key
        self.modifiers = {"ctrl": K.ctrl, "alt": K.alt, "shift": K.shift, "meta": K.cmd}
        self.keys = {
            "Enter": K.enter, "Backspace": K.backspace, "Tab": K.tab, "Escape": K.esc,
            "Delete": K.delete, "Home": K.home, "End": K.end,
            "PageUp": K.page_up, "PageDown": K.page_down,
            "ArrowLeft": K.left, "ArrowRight": K.right,
            "ArrowUp": K.up, "ArrowDown": K.down,
            **{f"F{n}": getattr(K, f"f{n}") for n in range(1, 13)},
        }
        if hasattr(K, "insert"):  # Macs have no Insert key
            self.keys["Insert"] = K.insert
        self.scroll_rest = [0.0, 0.0]

    def position(self) -> tuple[float, float] | None:
        return self.mouse.position

    def move(self, x: float, y: float) -> None:
        self.mouse.position = (x, y)

    def _hold(self, mods: list[str]):
        return self.keyboard.pressed(*(self.modifiers[m] for m in mods))

    def button_down(self, button: str, clicks: int, mods: list[str]) -> None:
        if OS == "mac":
            # macOS wants to be told that a press is part of a double click.
            # pynput counts this up by one itself when pressing.
            self.mouse._click = clicks - 1
        for m in mods:
            self.keyboard.press(self.modifiers[m])
        self.mouse.press(self.buttons[button])

    def button_up(self, button: str, mods: list[str]) -> None:
        self.mouse.release(self.buttons[button])
        for m in reversed(mods):
            self.keyboard.release(self.modifiers[m])

    def scroll(self, dx: float, dy: float) -> None:
        """Scroll by wheel notches; positive means right / down."""
        # pynput: positive dy is up everywhere. A Mac step is 10 px, not a
        # notch, and its horizontal axis runs the other way.
        steps = 10 if OS == "mac" else 1
        want = [
            self.scroll_rest[0] + dx * (-steps if OS == "mac" else 1),
            self.scroll_rest[1] - dy * steps,
        ]
        if OS == "windows":  # accepts fractions of a notch
            self.mouse.scroll(*want)
            return
        whole = [math.trunc(v) for v in want]
        self.scroll_rest = [v - w for v, w in zip(want, whole)]
        if any(whole):
            self.mouse.scroll(*whole)

    def key(self, name: str, mods: list[str]) -> None:
        key = self.keys.get(name) or (name if len(name) == 1 else None)
        if key is None:
            return
        with self._hold(mods):
            self.keyboard.press(key)
            self.keyboard.release(key)

    def text(self, text: str) -> None:
        self.keyboard.type(text)


def request_permissions() -> list[str]:
    """macOS only: trigger the permission prompts, return what is missing."""
    if OS != "mac":
        return []
    import ApplicationServices
    import Quartz

    missing = []
    if not Quartz.CGPreflightScreenCaptureAccess():
        Quartz.CGRequestScreenCaptureAccess()
        missing.append("Screen & System Audio Recording")
    prompt = {ApplicationServices.kAXTrustedCheckOptionPrompt: True}
    if not ApplicationServices.AXIsProcessTrustedWithOptions(prompt):
        missing.append("Accessibility")
    return missing


def keep_awake() -> None:
    """A sleeping computer can't be reached, so stay awake while running."""
    if OS == "mac":
        import os

        # -w: caffeinate quits by itself once this process is gone.
        subprocess.Popen(["caffeinate", "-di", "-w", str(os.getpid())])
    elif OS == "windows":
        import ctypes

        # ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x1 | 0x2)
