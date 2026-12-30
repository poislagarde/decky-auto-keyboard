"""Copies the input modules to a folder that an app can load them from."""
import os
import shutil
from pathlib import Path

GTK_MODULE = "im-autokbd.so"
GTK_LIST = "immodules.cache"
QT_MODULE = "libautokbd.so"
QT_PLUGINS = "qt"  # the folder to add to QT_PLUGIN_PATH
QT_ALLOWED = "qt-allowed"  # the newest Qt 6 minor version the Qt module may run in
REQUESTS = "requests"  # the FIFO; the modules know where it is from their own location

# The Qt 6 minor versions the Qt module is for. It is built against the oldest one. Raise the
# other after testing a newer one: apps on a Qt above it are off until they are switched on.
OLDEST_QT = 8
LAST_KNOWN_GOOD_QT = 12


def write(path: Path, data: bytes, mode: int) -> None:
    if path.exists() and path.read_bytes() == data:
        return
    # Replace by renaming, so a running app keeps the copy it has loaded.
    path.parent.mkdir(parents=True, exist_ok=True)
    new = path.with_name(path.name + ".new")
    new.write_bytes(data)
    new.chmod(mode)
    new.replace(path)


class InputModules:
    def __init__(self, bin_dir: str):
        self.bin = Path(bin_dir)

    def install_gtk(self, folder: Path, gtk_list: bytes) -> None:
        """gtk_list: the modules the app has already. GTK reads one list, so ours is added to it."""
        write(folder / GTK_MODULE, (self.bin / GTK_MODULE).read_bytes(), 0o755)
        entry = f'\n"{folder / GTK_MODULE}"\n"Steam" "Steam keyboard (Auto Keyboard)" "gtk30" "" ""\n'
        write(folder / GTK_LIST, gtk_list + entry.encode(), 0o644)
        self._make_requests(folder)

    def install_qt(self, folder: Path, newest: int) -> None:
        """newest: the newest Qt 6 minor version to run in."""
        write(folder / QT_ALLOWED, f"{newest}\n".encode(), 0o644)
        write(folder / QT_PLUGINS / "platforminputcontexts" / QT_MODULE, (self.bin / QT_MODULE).read_bytes(), 0o755)
        self._make_requests(folder)

    @staticmethod
    def _make_requests(folder: Path) -> None:
        fifo = folder / REQUESTS
        if not fifo.is_fifo():
            fifo.unlink(missing_ok=True)
            os.mkfifo(fifo, 0o600)

    @staticmethod
    def remove(folder: Path) -> None:
        shutil.rmtree(folder, ignore_errors=True)
