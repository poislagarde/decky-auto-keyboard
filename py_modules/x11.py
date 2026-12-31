"""The little of Xlib that the plugin needs, through ctypes, because Decky's Python has no X library."""
import ctypes
from pathlib import Path
from typing import Callable

POINTER, XID, INT, UINT, LONG = ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_uint, ctypes.c_long
CARDINAL = 6  # Xlib's constant for the type

x11 = ctypes.CDLL("libX11.so.6")
xtst = ctypes.CDLL("libXtst.so.6")
for library, name, result, *arguments in (
    (x11, "XOpenDisplay", POINTER, ctypes.c_char_p),
    (x11, "XCloseDisplay", INT, POINTER),
    (x11, "XDefaultRootWindow", XID, POINTER),
    (x11, "XSync", INT, POINTER, INT),
    (x11, "XFree", INT, POINTER),
    (x11, "XSetErrorHandler", POINTER, POINTER),
    (x11, "XInternAtom", XID, POINTER, ctypes.c_char_p, INT),
    (x11, "XQueryTree", INT, POINTER, XID, *[POINTER] * 4),
    (x11, "XGetGeometry", INT, POINTER, XID, *[POINTER] * 7),
    (x11, "XGetWindowProperty", INT, POINTER, XID, XID, LONG, LONG, INT, XID, *[POINTER] * 5),
    (x11, "XChangeProperty", INT, POINTER, XID, XID, XID, INT, INT, POINTER, INT),
    (x11, "XQueryPointer", INT, POINTER, XID, *[POINTER] * 7),
    (x11, "XCreateBitmapFromData", XID, POINTER, XID, ctypes.c_char_p, UINT, UINT),
    (x11, "XCreatePixmapCursor", XID, POINTER, XID, XID, POINTER, POINTER, UINT, UINT),
    (x11, "XGrabPointer", INT, POINTER, XID, INT, UINT, INT, INT, XID, XID, XID),
    (xtst, "XTestFakeRelativeMotionEvent", INT, POINTER, INT, INT, XID),
):
    function = getattr(library, name)
    function.restype, function.argtypes = result, arguments

# Without this, an error ends the process. A window that closes at the wrong moment is enough for one.
ignore_errors = ctypes.CFUNCTYPE(INT, POINTER, POINTER)(lambda display, error: 0)
x11.XSetErrorHandler(ctypes.cast(ignore_errors, POINTER))


def display_of(wanted: Callable[[Path, list[bytes]], bool]) -> str | None:
    """The X display of the first process that is wanted, going by its folder in /proc and its environment."""
    for process in Path("/proc").glob("[0-9]*"):
        try:
            variables = (process / "environ").read_bytes().split(b"\0")
            if not wanted(process, variables):
                continue
        except OSError:
            continue  # it exited, or isn't ours
        for variable in variables:
            if variable.startswith(b"DISPLAY=:"):
                return variable[8:].decode()
    return None


def app_display(app_id: int) -> str | None:
    """The X display that a Steam app runs on."""
    return display_of(lambda _, variables: b"SteamAppId=%d" % app_id in variables)


def steam_display() -> str | None:
    """The X display that Steam's own windows are on."""
    return display_of(lambda process, _: (process / "comm").read_bytes() == b"steamwebhelper\n")


class Display:
    def __init__(self, name: str):
        self.display = x11.XOpenDisplay(name.encode())
        if not self.display:
            raise RuntimeError(f"can't open display {name}")
        self.root = x11.XDefaultRootWindow(self.display)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        x11.XCloseDisplay(self.display)

    def sync(self) -> None:
        x11.XSync(self.display, False)

    def windows(self) -> list[int]:
        """The top-level windows."""
        root, parent, count = XID(), XID(), UINT()
        found = ctypes.POINTER(XID)()
        x11.XQueryTree(self.display, self.root, *map(ctypes.byref, (root, parent, found, count)))
        windows = found[:count.value] if found else []
        if found:
            x11.XFree(found)
        return windows

    def size(self, window: int) -> tuple[int, int]:
        """0, 0 if there is no such window."""
        width, height = UINT(), UINT()
        others = XID(), INT(), INT(), UINT(), UINT()
        root, x, y, border, depth = map(ctypes.byref, others)
        x11.XGetGeometry(self.display, window, root, x, y, ctypes.byref(width), ctypes.byref(height), border, depth)
        return width.value, height.value

    def number(self, window: int, name: str) -> int | None:
        """The value of a window's property that holds a number."""
        kind, form, count, left = XID(), INT(), XID(), XID()
        data = ctypes.POINTER(XID)()
        x11.XGetWindowProperty(
            self.display, window, x11.XInternAtom(self.display, name.encode(), False), 0, 1, False, CARDINAL,
            *map(ctypes.byref, (kind, form, count, left, data)))
        # Xlib extends the sign of large numbers, such as the app ids of non-Steam games.
        value = data[0] & 0xFFFFFFFF if data and count.value and form.value == 32 else None
        if data:
            x11.XFree(data)
        return value

    def set_number(self, window: int, name: str, value: int) -> None:
        replace = 0
        x11.XChangeProperty(self.display, window, x11.XInternAtom(self.display, name.encode(), False),
                            CARDINAL, 32, replace, ctypes.byref(XID(value)), 1)
        self.sync()
