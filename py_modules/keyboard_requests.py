"""Reads the requests that the input module writes from inside the apps' sandboxes."""
import asyncio
import os
import re
from pathlib import Path
from typing import Callable

# kind, Steam app id, the text field's x, y, width, height, the screen's width, height, and the
# age of the click. backend/request.h explains them.
REQUEST = re.compile(rb"(open|move|close) (\d{1,10})((?: -?\d{1,6}){7})")


def parse(line: bytes) -> tuple | None:
    match = REQUEST.fullmatch(line)
    if not match:
        return None
    return match[1].decode(), int(match[2]), *map(int, match[3].split())


class RequestReader:
    def __init__(self, on_request: Callable):
        self.on_request = on_request
        self.open: dict[str, tuple[int, tuple[int, int]]] = {}  # app id: descriptor, file identity

    def watch(self, fifos: dict[str, Path]) -> None:
        """Read exactly these FIFOs from now on."""
        loop = asyncio.get_running_loop()
        found = {}
        for app_id, path in fifos.items():
            stat = path.stat()
            found[app_id] = (stat.st_dev, stat.st_ino)
        for app_id, (fd, identity) in list(self.open.items()):
            if found.get(app_id) != identity:
                loop.remove_reader(fd)
                os.close(fd)
                del self.open[app_id]
        for app_id, identity in found.items():
            if app_id not in self.open:
                # Read-write, so it never reaches end of file when an app closes its side.
                fd = os.open(fifos[app_id], os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC)
                self.open[app_id] = (fd, identity)
                loop.add_reader(fd, self._read, fd)

    def _read(self, fd: int) -> None:
        try:
            data = os.read(fd, 4096)
        except BlockingIOError:
            return
        # Each request is one short write, so lines always arrive whole.
        for request in map(parse, data.splitlines()):
            if request:
                self.on_request(*request)
