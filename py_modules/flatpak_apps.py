"""Finds Flatpak apps the input modules work with, and sets them up in them."""
import configparser
import mmap
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from input_modules import GTK_LIST, LAST_KNOWN_GOOD_QT, OLDEST_QT, QT_PLUGINS, REQUESTS, InputModules, write

ARCH = "x86_64"  # what the modules are built for
GTK_MODULES = f"files/lib/{ARCH}-linux-gnu/gtk-3.0/3.0.0/{GTK_LIST}"
GTK_VARIABLE, QT_VARIABLE = "GTK_IM_MODULE_FILE", "QT_PLUGIN_PATH"

# Files that give a browser engine away, and the folders not worth searching for them.
ENGINE_FILES = {"resources.pak", "chrome_100_percent.pak", "libxul.so"}
SKIP = {"share", "include", "debug", "locale"}


@dataclass(frozen=True)
class App:
    id: str
    name: str
    group: str  # "web", "qt", "emulator" or "gtk"
    qt: int | None  # Qt 6 minor version. None: it uses the GTK module
    runtime: str
    active: Path

    @property
    def default(self) -> bool:
        return self.group in ("web", "qt")

    @property
    def variable(self) -> str:
        return GTK_VARIABLE if self.qt is None else QT_VARIABLE


def contains(program: Path, text: bytes) -> bool:
    """Whether a compiled program contains the text, such as the name of a library it needs."""
    try:
        with open(program, "rb") as file:
            if file.read(4) != b"\x7fELF":
                return False
            with mmap.mmap(file.fileno(), 0, prot=mmap.PROT_READ) as data:
                return data.find(text) >= 0
    except OSError:
        return False


def _has_engine(files: Path) -> bool:
    root = str(files)
    for folder, folders, names in os.walk(root):
        if not ENGINE_FILES.isdisjoint(names):
            return True
        deep = folder[len(root):].count("/") >= 4
        folders[:] = [] if deep else [name for name in folders if name not in SKIP]
    return False


def _qt(runtime: str) -> int | None:
    """The Qt 6 minor version of a runtime, if the module can load in it."""
    match = re.fullmatch(rf"org\.kde\.Platform/{ARCH}/6\.(\d+)", runtime)
    return int(match[1]) if match and int(match[1]) >= OLDEST_QT else None


def _metadata(active: Path) -> configparser.ConfigParser:
    metadata = configparser.ConfigParser(interpolation=None, strict=False)
    metadata.optionxform = str
    metadata.read(active / "metadata")
    return metadata


def _desktop_entry(active: Path, app_id: str, key: str) -> str:
    try:
        entry = (active / "export/share/applications" / f"{app_id}.desktop").read_text()
    except OSError:
        return ""
    match = re.search(rf"^{key}=(.+)$", entry, re.M)
    return match[1].strip() if match else ""


class FlatpakApps:
    def __init__(self, modules: InputModules, home: str):
        self.modules = modules
        self.home = home
        self.user_installation = Path(home, ".local/share/flatpak")
        self._groups: dict[Path, str | None] = {}
        self._installations: list[Path] = []

    def _flatpak(self, *args: str) -> str:
        # A clean environment: Decky's own LD_LIBRARY_PATH breaks system programs.
        env = {"HOME": self.home, "PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8"}
        done = subprocess.run(["flatpak", *args], env=env, capture_output=True, text=True, timeout=20)
        if done.returncode:
            raise RuntimeError(done.stderr.strip() or f"flatpak {args[0]} failed")
        return done.stdout.strip()


    # -- Finding apps

    def _group(self, active: Path, app_id: str, runtime: str, command: str) -> str | None:
        deploy = active.resolve()  # changes with every update of the app
        if deploy not in self._groups:
            if _has_engine(deploy / "files"):
                group = "web"
            elif _qt(runtime):
                emulator = "Emulator" in _desktop_entry(active, app_id, "Categories").split(";")
                group = "emulator" if emulator else "qt"
            elif contains(deploy / "files/bin" / command, b"libgtk-3.so.0\0"):
                group = "gtk"
            else:
                group = None
            self._groups[deploy] = group
        return self._groups[deploy]

    def find(self) -> list[App]:
        """Installed apps the modules can work with."""
        self._installations = [self.user_installation, *map(Path, self._flatpak("--installations").splitlines())]
        apps = {}
        for installation in self._installations:
            for active in installation.glob("app/*/current/active"):
                app_id = active.parts[-3]
                try:
                    section = _metadata(active)["Application"]
                    runtime, command = section["runtime"], section.get("command", app_id)
                except (configparser.Error, KeyError):
                    continue
                if app_id in apps or f"/{ARCH}/" not in runtime:
                    continue
                group = self._group(active, app_id, runtime, command)
                if group:
                    name = _desktop_entry(active, app_id, "Name") or app_id
                    qt = _qt(runtime) if group in ("qt", "emulator") else None
                    apps[app_id] = App(app_id, name, group, qt, runtime, active)
        return list(apps.values())

    # -- Setting them up

    def folder(self, app_id: str) -> Path:
        return Path(self.home, ".var/app", app_id, "data/auto-keyboard")

    def requests(self, app_id: str) -> Path:
        return self.folder(app_id) / REQUESTS

    def _overrides_file(self, app_id: str) -> Path:
        return self.user_installation / "overrides" / app_id

    def _overrides(self, app_id: str) -> str:
        file = self._overrides_file(app_id)
        return file.read_text() if file.exists() else ""

    def _value(self, app: App, runtime: Path) -> str:
        if app.qt is None:
            return str(self.folder(app.id) / GTK_LIST)
        # An override replaces the app's own search path, so that has to follow ours.
        path = str(self.folder(app.id) / QT_PLUGINS)
        for source in (app.active, runtime):
            own = _metadata(source).get("Environment", QT_VARIABLE, fallback="")
            if own:
                return f"{path}:{own}"
        return path

    def install(self, app: App) -> None:
        """Set the app up, or refresh it. A running app picks it up when restarted."""
        runtimes = (i / "runtime" / app.runtime / "active" for i in self._installations)
        runtime = next((path for path in runtimes if path.exists()), None)
        if not runtime:
            raise RuntimeError(f"its runtime ({app.runtime}) isn't installed")
        folder, variable, value = self.folder(app.id), app.variable, self._value(app, runtime)
        current = re.search(rf"^{variable}\s*=\s*(.*)$", self._overrides(app.id), re.M)
        if current and str(folder) not in current[1]:
            raise RuntimeError(f"it already has an override for {variable}")
        if app.qt is not None:
            self.modules.install_qt(folder, max(app.qt, LAST_KNOWN_GOOD_QT))
        elif (runtime / GTK_MODULES).exists():
            self.modules.install_gtk(folder, (runtime / GTK_MODULES).read_bytes())
        else:
            raise RuntimeError(f"its runtime ({app.runtime}) has no GTK 3 input modules")
        if not current or current[1] != value:
            self._flatpak("override", "--user", f"--env={variable}={value}", app.id)

    def remove(self, app_id: str) -> None:
        file, folder, text = self._overrides_file(app_id), self.folder(app_id), self._overrides(app_id)
        # flatpak's --unset-env would record a new "unset" override; delete the line instead,
        # and the section or the file if that leaves it empty.
        names = f"{GTK_VARIABLE}|{QT_VARIABLE}"
        kept = re.sub(rf"^(?:{names})\s*=.*{re.escape(str(folder))}.*\n", "", text, flags=re.M)
        if kept != text:
            kept = re.sub(r"\n*\[Environment\]\s*(?=\[|\Z)", "\n", kept).lstrip("\n")
            if kept.strip():
                write(file, kept.encode(), 0o644)
            else:
                file.unlink()
        self.modules.remove(folder)

    def installed(self) -> list[str]:
        """Apps that are set up now, including ones that have since been uninstalled."""
        return [path.parts[-3] for path in Path(self.home, ".var/app").glob("*/data/auto-keyboard")]
