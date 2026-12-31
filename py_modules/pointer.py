"""Keeps the pointer in place while Steam gives the trackpad back to an app."""
import ctypes
import time
from typing import Callable

from x11 import INT, UINT, XID, Display, x11, xtst

# Seconds. The jump starts within 0.1 of closing the keyboard and glides for about as long.
AT_LEAST = 0.17
AT_MOST = 0.37
QUIET = 0.04  # without movement, and it's over
POLL = 0.004
SETTLE = 0.012  # what a move takes to arrive, by way of gamescope
TREMBLE = 2  # pixels. A resting finger moves the pointer this much


class Pointer(Display):
    def position(self) -> tuple[int, int]:
        windows = [XID(), XID()]
        x, y, window_x, window_y = numbers = [INT() for _ in range(4)]
        references = [ctypes.byref(value) for value in (*windows, *numbers, UINT())]
        x11.XQueryPointer(self.display, self.root, *references)
        return x.value, y.value

    def hide(self) -> bool:
        """Until this is closed. Uses a grab with an empty cursor, so the app doesn't see movement either."""
        bitmap = x11.XCreateBitmapFromData(self.display, self.root, b"\0", 1, 1)
        color = ctypes.create_string_buffer(32)  # an XColor
        empty = x11.XCreatePixmapCursor(self.display, bitmap, bitmap, color, color, 0, 0)
        asynchronous = 1
        grabbed = x11.XGrabPointer(
            self.display, self.root, False, 0, asynchronous, asynchronous, 0, empty, 0) == 0
        self.sync()
        return grabbed

    def move(self, right: int, down: int) -> None:
        # Relative, because gamescope takes absolute positions to be within the window.
        xtst.XTestFakeRelativeMotionEvent(self.display, right, down, 0)
        self.sync()


def hold(display: str, held: Callable[[], None]) -> str:
    """Hide the pointer, call held, wait until the jump is over, and put the pointer back.
    Returns what happened, for the log."""
    with Pointer(display) as pointer:
        home = last = pointer.position()
        hidden = pointer.hide()
        held()
        start = moved = time.monotonic()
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
