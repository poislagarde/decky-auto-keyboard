"""Passes touches on to the app while Steam's keyboard is open.

Steam's window takes every touch then, also outside the keyboard. gamescope goes by a property of
that window when a finger comes down, and the finger stays with the window it gave it to. So clear
the property for that moment only, and repeat what the finger does with a virtual touchscreen."""
import ctypes
import os
import re
import struct
import subprocess
import time
from typing import Callable, Iterable

from pointer import Pointer
from x11 import Display, app_display, steam_display

FOCUS = "STEAM_INPUT_FOCUS"
KEYBOARD = 2  # Steam has the pointer and touches, and the app has the text focus

# Seconds
FOCUS_TIMEOUT = 0.25
FOCUS_SETTLE = 0.01  # what gamescope needs after it announces the focus, and for a touch to arrive
SCALE_SETTLE = 0.05  # a few frames: it only updates the scale of a window when it draws
DEVICE_SETTLE = 0.6  # until gamescope listens to a new touchscreen

# Older versions of gamescope rotate the touches of any touchscreen like those of the Deck's own.
OLDEST_GAMESCOPE = (3, 16, 18)
NEARLY = 2  # pixels. A window this close to the screen's size counts as large as the screen
LARGEST_SCALE = 2  # what SteamOS has gamescope enlarge small windows to at most


def gamescope_version() -> tuple[int, ...]:
    # Decky's own libraries, which it sets this for, don't suit other programs.
    environment = {name: value for name, value in os.environ.items() if name != "LD_LIBRARY_PATH"}
    result = subprocess.run(["gamescope", "--version"], env=environment, timeout=5, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    match = re.search(r"version v?(\d+(?:\.\d+)+)", result.stdout)
    return tuple(map(int, match[1].split("."))) if match else ()


class Touchscreen:
    """See the kernel's documentation of uinput and of the multi-touch protocol (type B).
    Positions are from 0 to 1."""
    FINGERS = 10
    MAX = 65535
    SYNC, KEY, ABSOLUTE = 0, 1, 3
    BUTTON_TOUCH, X, Y, SLOT, SLOT_X, SLOT_Y, TRACKING_ID = 0x14A, 0x00, 0x01, 0x2F, 0x35, 0x36, 0x39
    DIRECT = 1  # it's on a screen

    def __init__(self):
        self.libc = ctypes.CDLL(None, use_errno=True)
        self.down: set[int] = set()
        self.touches = 0
        self.device = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            for kind in (self.KEY, self.ABSOLUTE):
                self._control(0x40045564, kind)  # UI_SET_EVBIT
            self._control(0x40045565, self.BUTTON_TOUCH)  # UI_SET_KEYBIT
            self._control(0x4004556E, self.DIRECT)  # UI_SET_PROPBIT
            for axis, largest in ((self.X, self.MAX), (self.Y, self.MAX), (self.SLOT, self.FINGERS - 1),
                                  (self.SLOT_X, self.MAX), (self.SLOT_Y, self.MAX), (self.TRACKING_ID, self.MAX)):
                self._control(0x40045567, axis)  # UI_SET_ABSBIT
                resolution = 0 if axis in (self.SLOT, self.TRACKING_ID) else 400
                self._control(0x401C5504, struct.pack("Hxx6i", axis, 0, 0, largest, 0, 0, resolution))  # UI_ABS_SETUP
            virtual = 6
            self._control(0x405C5503, struct.pack("4H80sI", virtual, 0, 0, 1, b"Auto Keyboard", 0))  # UI_DEV_SETUP
            self._control(0x5501, 0)  # UI_DEV_CREATE
        except OSError:
            os.close(self.device)
            raise
        self.ready = time.monotonic() + DEVICE_SETTLE

    def _control(self, request: int, argument: int | bytes) -> None:
        value = argument if isinstance(argument, bytes) else ctypes.c_long(argument)
        if self.libc.ioctl(self.device, ctypes.c_ulong(request), value) < 0:
            raise OSError(ctypes.get_errno(), f"uinput refused {request:#x}")

    def _send(self, *events: tuple[int, int, int]) -> None:
        os.write(self.device, b"".join(struct.pack("llHHi", 0, 0, *event) for event in (*events, (self.SYNC, 0, 0))))

    def _position(self, x: float, y: float) -> list[tuple[int, int, int]]:
        across, down = (round(min(max(value, 0), 1) * self.MAX) for value in (x, y))
        return [(self.ABSOLUTE, axis, value)
                for axis, value in ((self.SLOT_X, across), (self.SLOT_Y, down), (self.X, across), (self.Y, down))]

    def press(self, finger: int, x: float, y: float) -> None:
        self.touches = (self.touches + 1) % self.MAX
        self.down.add(finger)
        self._send((self.ABSOLUTE, self.SLOT, finger), (self.ABSOLUTE, self.TRACKING_ID, self.touches),
                   *self._position(x, y), (self.KEY, self.BUTTON_TOUCH, 1))

    def move(self, finger: int, x: float, y: float) -> None:
        if finger in self.down:
            self._send((self.ABSOLUTE, self.SLOT, finger), *self._position(x, y))

    def lift(self, finger: int) -> None:
        if finger in self.down:
            self.down.remove(finger)
            self._send((self.ABSOLUTE, self.SLOT, finger), (self.ABSOLUTE, self.TRACKING_ID, -1),
                       (self.KEY, self.BUTTON_TOUCH, int(bool(self.down))))

    def close(self) -> None:
        for finger in list(self.down):
            self.lift(finger)
        os.close(self.device)  # which removes it


def scaling(app: Display, steam: Display) -> Callable[[float, float], tuple[float, float]] | None:
    """How gamescope turns a position on the screen into one in the app's window, as a part of the
    screen's size. None if the window is as large as the screen."""
    screen = steam.size(steam.root)
    window = app.size(steam.number(steam.root, "GAMESCOPE_FOCUSED_WINDOW") or 0)
    if not all(window) or all(abs(large - small) <= NEARLY for large, small in zip(screen, window)):
        return None
    scale = min(LARGEST_SCALE, *(large / small for large, small in zip(screen, window)))
    edges = [(large - small * scale) / 2 for large, small in zip(screen, window)]
    return lambda *at: tuple((part * size - edge) / scale / size for part, size, edge in zip(at, screen, edges))


class Touches:
    """The fingers that are passed on."""

    def __init__(self, touchscreen: Touchscreen):
        self.touchscreen = touchscreen
        self.scalings: dict[int, Callable | None] = {}
        self.displays: dict[int, tuple[str, str]] = {}  # app id: the app's, Steam's

    def change(self, app_id: int, changes: Iterable[tuple[str, int, float, float]]) -> str:
        """Do what fingers did: ("press" or "move" or "lift", finger, x, y). Returns what went wrong, if
        anything, for the log."""
        problems = []
        for kind, finger, x, y in changes:
            if not 0 <= finger < Touchscreen.FINGERS:
                continue
            if kind == "press":
                problems.append(self._press(app_id, finger, x, y))
            elif kind == "move":
                # Steam's window has the focus again, so gamescope doesn't scale this for the app.
                scale = self.scalings.get(finger)
                self.touchscreen.move(finger, *(scale(x, y) if scale else (x, y)))
            elif kind == "lift":
                self.touchscreen.lift(finger)
        return ", ".join(filter(None, problems))

    def _press(self, app_id: int, finger: int, x: float, y: float) -> str | None:
        self.touchscreen.lift(finger)
        time.sleep(max(0, self.touchscreen.ready - time.monotonic()))
        if app_id not in self.displays:
            found = app_display(app_id), steam_display()
            if not all(found):
                return "no display"
            self.displays[app_id] = found
        app_name, steam_name = self.displays[app_id]
        try:
            with Display(steam_name) as steam:
                return self._press_in(app_name, steam, app_id, finger, x, y)
        except RuntimeError:
            del self.displays[app_id]  # the app may be on another one now
            raise

    def _press_in(self, app_name: str, steam: Display, app_id: int, finger: int, x: float, y: float) -> str | None:
        window = next((window for window in steam.windows() if steam.number(window, FOCUS) == KEYBOARD), None)
        if window is None:
            return "the keyboard isn't open over an app"
        start = time.monotonic()
        try:
            # The switch makes gamescope repeat the pointer's position, and Chrome closes its
            # touch menu at any sign of the pointer.
            with Pointer(app_name) as pointer:
                pointer.hide()
                self.scalings[finger] = scaling(pointer, steam)
                steam.set_number(window, FOCUS, 0)
                while steam.number(steam.root, "GAMESCOPE_FOCUSED_APP") != app_id:
                    if time.monotonic() - start > FOCUS_TIMEOUT:
                        return "the app didn't get the focus"
                    time.sleep(0.001)
                time.sleep(SCALE_SETTLE if self.scalings[finger] else FOCUS_SETTLE)
            self.touchscreen.press(finger, x, y)
            time.sleep(FOCUS_SETTLE)
        finally:
            steam.set_number(window, FOCUS, KEYBOARD)
            if self.scalings.get(finger):
                time.sleep(SCALE_SETTLE)
        return None
