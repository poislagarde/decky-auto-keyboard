"""Keeps the pointer in place while Steam gives the trackpad back to an app."""
import ctypes
import time
from pathlib import Path

# Seconds. The jump starts within 0.1 of closing the keyboard and glides for about as long.
AT_LEAST = 0.15
AT_MOST = 0.35
QUIET = 0.04  # without movement, and it's over
POLL = 0.004
SETTLE = 0.012  # what a move takes to arrive, by way of gamescope
TREMBLE = 2  # pixels. A resting finger moves the pointer this much


def app_display(app_id: int) -> str | None:
    """The X display that a Steam app runs on."""
    wanted = b"SteamAppId=%d" % app_id
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            variables = (proc / "environ").read_bytes().split(b"\0")
        except OSError:
            continue  # it exited, or isn't ours
        if wanted in variables:
            for variable in variables:
                if variable.startswith(b"DISPLAY=:"):
                    return variable[8:].decode()
    return None


class Pointer:
    def __init__(self, display: str):
        self.x11 = x11 = ctypes.CDLL("libX11.so.6")
        self.xtst = ctypes.CDLL("libXtst.so.6")
        pointer, xid, integer, unsigned = ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_uint
        for library, name, result, *arguments in (
            (x11, "XOpenDisplay", pointer, ctypes.c_char_p),
            (x11, "XCloseDisplay", integer, pointer),
            (x11, "XDefaultRootWindow", xid, pointer),
            (x11, "XSync", integer, pointer, integer),
            (x11, "XQueryPointer", integer, pointer, xid, *[pointer] * 7),
            (x11, "XCreateBitmapFromData", xid, pointer, xid, ctypes.c_char_p, unsigned, unsigned),
            (x11, "XCreatePixmapCursor", xid, pointer, xid, xid, pointer, pointer, unsigned, unsigned),
            (x11, "XGrabPointer", integer, pointer, xid, integer, unsigned, integer, integer, xid, xid, xid),
            (self.xtst, "XTestFakeRelativeMotionEvent", integer, pointer, integer, integer, xid),
        ):
            function = getattr(library, name)
            function.restype, function.argtypes = result, arguments
        self.display = self.x11.XOpenDisplay(display.encode())
        if not self.display:
            raise RuntimeError(f"can't open display {display}")
        self.root = self.x11.XDefaultRootWindow(self.display)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.x11.XCloseDisplay(self.display)

    def position(self) -> tuple[int, int]:
        windows = [ctypes.c_ulong(), ctypes.c_ulong()]
        x, y, window_x, window_y = numbers = [ctypes.c_int() for _ in range(4)]
        buttons = ctypes.c_uint()
        references = [ctypes.byref(value) for value in (*windows, *numbers, buttons)]
        self.x11.XQueryPointer(self.display, self.root, *references)
        return x.value, y.value

    def hide(self) -> bool:
        """Until this is closed. Uses a grab with an empty cursor, so the app doesn't see movement either."""
        bitmap = self.x11.XCreateBitmapFromData(self.display, self.root, b"\0", 1, 1)
        color = ctypes.create_string_buffer(32)  # an XColor
        empty = self.x11.XCreatePixmapCursor(self.display, bitmap, bitmap, color, color, 0, 0)
        asynchronous = 1
        grabbed = self.x11.XGrabPointer(
            self.display, self.root, False, 0, asynchronous, asynchronous, 0, empty, 0) == 0
        self.x11.XSync(self.display, False)
        return grabbed

    def move(self, right: int, down: int) -> None:
        # Relative, because gamescope takes absolute positions to be within the window.
        self.xtst.XTestFakeRelativeMotionEvent(self.display, right, down, 0)
        self.x11.XSync(self.display, False)


def hold(display: str) -> str:
    """Hide the pointer until the jump is over, and put it back. Returns what happened, for the log."""
    start = time.monotonic()
    with Pointer(display) as pointer:
        home = last = pointer.position()
        hidden = pointer.hide()
        moved = start
        while (now := time.monotonic()) - start < AT_MOST:
            x, y = pointer.position()
            if abs(x - last[0]) + abs(y - last[1]) > TREMBLE:
                last, moved = (x, y), now
            if now - start >= AT_LEAST and now - moved >= QUIET:
                break
            time.sleep(POLL)
        jumped = (x - home[0], y - home[1])
        for _ in range(3):
            x, y = pointer.position()
            if (x, y) == home:
                break
            pointer.move(home[0] - x, home[1] - y)
            time.sleep(SETTLE)
        left = (x - home[0], y - home[1])
    took = round((time.monotonic() - start) * 1000)
    return f"jumped {jumped}, {left} left, {took} ms{'' if hidden else ', not hidden'}"
