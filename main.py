import asyncio
import os
from pathlib import Path
from typing import Callable

import decky
from flatpak_apps import App, FlatpakApps
from input_modules import LAST_KNOWN_GOOD_QT, InputModules
from keyboard_requests import RequestReader
from native_apps import NativeApps, Shortcut
from pointer import hold
from settings import SettingsManager
from touch import OLDEST_GAMESCOPE, Touches, Touchscreen, gamescope_version
from x11 import app_display


def running_processes() -> list[tuple[Path, dict[bytes, bytes]]]:
    """Every process of this user, with its environment."""
    found = []
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            variables = (proc / "environ").read_bytes().split(b"\0")
        except OSError:
            continue  # it exited, or isn't ours
        found.append((proc, dict(variable.partition(b"=")[::2] for variable in variables)))
    return found


def has_old_module(proc: Path, folder: bytes) -> bool:
    """Whether it loaded a module from this folder that has been replaced since."""
    try:
        lines = (proc / "maps").read_bytes().splitlines()
    except OSError:
        return False
    return any(folder in line and line.endswith(b".so (deleted)") for line in lines)


class Plugin:
    async def _main(self):
        modules = InputModules(os.path.join(decky.DECKY_PLUGIN_DIR, "bin"))
        self.flatpaks = FlatpakApps(modules, decky.DECKY_USER_HOME)
        self.native = NativeApps(modules, decky.DECKY_USER_HOME)
        self.settings = SettingsManager(name="settings", settings_directory=decky.DECKY_PLUGIN_SETTINGS_DIR)
        self.reader = RequestReader(self._request)
        self.lock = asyncio.Lock()
        self.touches: Touches | None = None
        self.touch_lock = asyncio.Lock()
        try:
            await self._apply()
        except Exception:
            decky.logger.exception("Could not set the apps up")

    async def _unload(self):
        self.reader.watch({})
        if self.touches:
            self.touches.touchscreen.close()
            self.touches = None

    # Decky also runs this when it updates the plugin; _main then sets the apps up again.
    async def _uninstall(self):
        self.reader.watch({})
        for source in (self.flatpaks, self.native):
            for app_id in source.installed():
                source.remove(app_id)

    def _request(self, kind: str, *numbers: int):
        asyncio.create_task(decky.emit("keyboard_request", kind, *numbers))
        if kind == "open" and numbers[-1] < 0 and not self.touches:
            # It was a finger. The next one may be for the app, and a new touchscreen isn't ready at once.
            asyncio.create_task(self.touch(numbers[0], []))

    def _enabled(self, app: App | Shortcut) -> bool:
        if app.qt is not None and app.qt > LAST_KNOWN_GOOD_QT:
            # Off until switched on, once for each such version.
            return self.settings.getSetting("untested_qt", {}).get(app.id, 0) >= app.qt
        return self.settings.getSetting("apps", {}).get(app.id, app.default)

    def _choose(self, app: App | Shortcut, enabled: bool) -> None:
        """Save the user's choice. Only what differs from the default is kept."""
        chosen = {**self.settings.getSetting("apps", {}), app.id: enabled}
        if enabled == app.default:
            del chosen[app.id]
        self.settings.setSetting("apps", chosen)
        untested = {**self.settings.getSetting("untested_qt", {})}
        untested.pop(app.id, None)
        if enabled and app.qt is not None and app.qt > LAST_KNOWN_GOOD_QT:
            untested[app.id] = app.qt
        self.settings.setSetting("untested_qt", untested)

    def _set_up(self, change: tuple[str, bool] | None = None) -> tuple[list[dict], dict[str, Path]]:
        """Bring every app in line with the settings. Returns the panel's list and the pipes to read."""
        sources = {app: source for source in (self.flatpaks, self.native) for app in source.find()}
        apps = sorted(sources, key=lambda app: app.name.casefold())
        for app in apps:
            if change and app.id == change[0]:
                self._choose(app, change[1])
        enabled = {app.id: self._enabled(app) for app in apps}
        errors, pipes = {}, {}

        for source in (self.flatpaks, self.native):
            for app_id in source.installed():
                if not enabled.get(app_id):
                    source.remove(app_id)
        for app, source in sources.items():
            if enabled[app.id]:
                try:
                    source.install(app)
                    pipes[app.id] = source.requests(app.id)
                except Exception as error:
                    decky.logger.exception("Could not set up %s", app.id)
                    errors[app.id] = str(error)

        processes = running_processes()

        def needs_restart(app: App | Shortcut) -> bool:
            """Whether it's running, and was started with the other setting or an older module."""
            native = isinstance(app, Shortcut)
            name, value = (b"SteamAppId", str(app.app_id)) if native else (b"FLATPAK_ID", app.id)
            folder = os.fsencode(sources[app].folder(app.id))
            return any(
                (folder in env.get(app.variable.encode(), b"")) != enabled[app.id] or has_old_module(proc, folder)
                for proc, env in processes if env.get(name) == value.encode()
            )

        return [{
            "id": app.id,
            "name": app.name,
            "group": app.group,
            "enabled": enabled[app.id],
            "needsRestart": needs_restart(app),
            "untestedQt": f"6.{app.qt}" if app.qt is not None and app.qt > LAST_KNOWN_GOOD_QT else None,
            "error": errors.get(app.id),
            "shortcut": {"appId": app.app_id, "pluginPath": self.native.plugin_path(app.id)}
            if isinstance(app, Shortcut) else None,
        } for app in apps], pipes

    async def _apply(self, change: tuple[str, bool] | None = None) -> list[dict]:
        async with self.lock:
            listed, pipes = await asyncio.to_thread(self._set_up, change)
            self.reader.watch(pipes)
            return listed

    # Runs when the panel opens. Applying again covers apps installed since the last time.
    async def get_apps(self):
        return await self._apply()

    async def set_enabled(self, app_id: str, enabled: bool):
        return await self._apply((app_id, enabled))

    async def hold_pointer(self, app_id: int):
        """Returns when the pointer is held. It's let go a moment later."""
        loop = asyncio.get_running_loop()
        held = asyncio.Event()

        def run():
            display = app_display(app_id)
            return hold(display, lambda: loop.call_soon_threadsafe(held.set)) if display else "it has no display"

        async def log():
            try:
                decky.logger.info("Held the pointer of %s: %s", app_id, await asyncio.to_thread(run))
            except Exception:
                decky.logger.exception("Could not hold the pointer")
            finally:
                held.set()

        self.holding = asyncio.create_task(log())
        await held.wait()

    async def touch(self, app_id: int, changes: list[tuple[str, int, float, float]]):
        """Touch the app while Steam's keyboard is open over it. See Touches.change."""
        def run():
            if not self.touches:
                if gamescope_version() < OLDEST_GAMESCOPE:
                    return "gamescope is too old"
                self.touches = Touches(Touchscreen())
            return self.touches.change(app_id, changes)

        async with self.touch_lock:
            try:
                if problem := await asyncio.to_thread(run):
                    decky.logger.warning("Did not pass a touch on to %s: %s", app_id, problem)
            except Exception:
                decky.logger.exception("Could not pass a touch on")
