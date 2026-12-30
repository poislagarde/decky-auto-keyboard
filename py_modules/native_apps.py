"""Finds Steam shortcuts to Qt 6 programs that aren't Flatpaks, such as Konsole.

They load the module through QT_PLUGIN_PATH in the shortcut's launch options, which only
Steam can change while it runs, so the frontend does that part."""
import re
import struct
from dataclasses import dataclass
from pathlib import Path

from flatpak_apps import QT_VARIABLE, contains
from input_modules import LAST_KNOWN_GOOD_QT, OLDEST_QT, QT_PLUGINS, REQUESTS, InputModules

LIBRARY = Path("/usr/lib/libQt6Core.so.6")  # a link to libQt6Core.so.6.<minor>.<patch>


@dataclass(frozen=True)
class Shortcut:
    app_id: int
    name: str
    qt: int
    group = "native"
    default = False
    variable = QT_VARIABLE

    @property
    def id(self) -> str:
        return f"steam:{self.app_id}"


def parse_shortcuts(data: bytes) -> list[dict]:
    """Read Steam's binary shortcuts.vdf."""
    position = 0

    def text() -> str:
        nonlocal position
        end = data.index(0, position)
        value = data[position:end].decode(errors="replace")
        position = end + 1
        return value

    def table() -> dict:
        nonlocal position
        entries = {}
        while position < len(data):
            kind = data[position]
            position += 1
            if kind == 8:
                break
            key = text().lower()
            if kind == 0:
                entries[key] = table()
            elif kind == 1:
                entries[key] = text()
            elif kind == 2:
                entries[key] = struct.unpack_from("<I", data, position)[0]
                position += 4
            else:
                raise ValueError(f"unknown field type {kind}")
        return entries

    return list(table().get("shortcuts", {}).values())


def system_qt() -> int | None:
    """The Qt 6 minor version of SteamOS, if the module can load in it."""
    match = re.search(r"\.so\.6\.(\d+)", str(LIBRARY.resolve()))
    return int(match[1]) if match and int(match[1]) >= OLDEST_QT else None


class NativeApps:
    def __init__(self, modules: InputModules, home: str):
        self.modules = modules
        self.steam = Path(home, ".local/share/Steam")
        self.root = Path(home, ".local/share/auto-keyboard")
        self._qt6: dict[tuple[Path, int], bool] = {}

    def find(self) -> list[Shortcut]:
        qt = system_qt()
        # The account in use is the one whose shortcuts changed last.
        files = sorted(self.steam.glob("userdata/*/config/shortcuts.vdf"), key=lambda file: file.stat().st_mtime)
        if not files or qt is None:
            return []
        return [
            Shortcut(shortcut["appid"], shortcut["appname"], qt)
            for shortcut in parse_shortcuts(files[-1].read_bytes())
            if "appid" in shortcut and "appname" in shortcut
            and self._uses_qt6(Path(shortcut.get("exe", "").strip('"')))
        ]

    def _uses_qt6(self, program: Path) -> bool:
        try:
            version = (program, program.stat().st_mtime_ns)
            if version not in self._qt6:
                with open(program, "rb") as file:
                    appimage = file.read(10)[8:] == b"AI"  # large, and brings its own Qt
                self._qt6[version] = not appimage and contains(program, b"libQt6")
            return self._qt6[version]
        except OSError:
            return False

    def folder(self, app_id: str) -> Path:
        return self.root / app_id.removeprefix("steam:")

    def requests(self, app_id: str) -> Path:
        return self.folder(app_id) / REQUESTS

    def plugin_path(self, app_id: str) -> str:
        return str(self.folder(app_id) / QT_PLUGINS)

    def install(self, app: Shortcut) -> None:
        self.modules.install_qt(self.folder(app.id), max(app.qt, LAST_KNOWN_GOOD_QT))

    def remove(self, app_id: str) -> None:
        self.modules.remove(self.folder(app_id))
        if self.root.exists() and not any(self.root.iterdir()):
            self.root.rmdir()

    def installed(self) -> list[str]:
        return [f"steam:{folder.name}" for folder in self.root.glob("*")]
