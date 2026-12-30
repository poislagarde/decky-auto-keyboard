# Auto Keyboard

A [Decky](https://decky.xyz) plugin for the Steam Deck. In Gaming Mode, it opens the
Steam keyboard when you tap or click a text field in web browsers and other apps.

- The keyboard shows at the top or the bottom of the screen, whichever leaves the text
  field clear. If the text cursor ends up under it while you type, it moves.
- Tapping a field that already has focus opens the keyboard again.
- A field that focuses itself, for example when a page loads, doesn't open it.
- Enter closes it, as with Steam's own text fields.
- Closing it with the trackpad doesn't click in the app or move the pointer: see
  [Closing the keyboard](#closing-the-keyboard).

## Apps

The plugin finds installed apps that it can work with. Choose which ones it acts on in
the Decky menu, and restart an app after changing it.

| Apps | Default |
|---|---|
| Browsers and web apps: Flatpaks built on Chromium, Electron or Firefox | On |
| Other apps: Flatpaks built with Qt 6, such as qBittorrent and Moonlight | On, up to the [last known good Qt](#qt-versions) |
| Emulators built with Qt 6 | Off |
| SteamOS apps: Steam shortcuts to Qt 6 programs, such as Konsole | Off |
| May not work: Flatpaks that use GTK 3. Some only use it for file dialogs | Off |

In Konsole, the whole terminal is one text field, so a tap anywhere in it opens the
keyboard.

Not supported: apps built with Qt 5, GTK 4 or Java, AppImages, and ARM devices.

An app installed after the plugin is picked up the next time you open the plugin in the
Decky menu, or when Decky starts.

## Install

In Decky, turn on Settings → General → Developer mode. Then go to Settings → Developer
→ Install Plugin from URL and enter:

```
https://github.com/poislagarde/decky-auto-keyboard/releases/latest/download/decky-auto-keyboard.zip
```

## How it works

In Gaming Mode, SteamOS tells apps to load an input module that opens the Steam keyboard
(`GTK_IM_MODULE=Steam`, `QT_IM_MODULE=steam`). That module is missing in Flatpak
sandboxes, and SteamOS has none for Qt 6. This plugin brings its own two:

- **GTK 3** (`backend/gtk`), also for Chromium, Electron and Firefox, which use GTK for
  text input. Apps find it through `GTK_IM_MODULE_FILE`.
- **Qt 6** (`backend/qt`). Apps find it through `QT_PLUGIN_PATH`.

For each Flatpak that is on, the plugin puts the module in
`~/.var/app/<app>/data/auto-keyboard` and sets the variable with a user Flatpak override.
For a SteamOS app, it uses `~/.local/share/auto-keyboard/<app id>` and the shortcut's
launch options. The apps themselves aren't changed, so their updates don't affect it. Switching an
app off undoes all of this, and so does uninstalling the plugin, except for launch options:
switch SteamOS apps off first. A leftover setting there does nothing.

The modules watch focus, taps, clicks and the text cursor, and write requests to a named
pipe in the same folder. The plugin's backend reads those pipes
(`py_modules/keyboard_requests.py`), and its frontend asks Steam to open the keyboard and
tells it where the field is (`src/keyboard.ts`).

### Closing the keyboard

When you close Steam's keyboard by clicking a key with the trackpad, Steam closes it as soon
as you press the trackpad, and gives control back to the app while you are still pressing.
That causes two issues in the app, with or without this plugin. The plugin fixes both:

- **Stray clicks.** The app receives the rest of the click, which can select text or click in
  the text field again. The plugin keeps the keyboard open until you release the trackpad
  (`closeOnRelease` in `src/keyboard.ts`).
- **A jumping pointer.** If your finger stays on the trackpad, its position can be taken for a
  movement. The plugin hides the pointer until the jump is over, 0.15 to 0.35 seconds, and
  puts it back where it was (`py_modules/pointer.py`).

To detect when the keyboard is closing, the plugin uses `SetVirtualKeyboardHidden`,
`vgp_onbuttondown` and `vgp_onbuttonup`, which are internal to Steam. They may change in the
future, which would break these two fixes. The rest of the plugin should keep working.

### Qt versions

The Qt module extends a part of Qt that can change in any release, though it didn't between
6.8 and 6.12. So the plugin keeps the newest Qt it was tested with, `LAST_KNOWN_GOOD_QT` in
`py_modules/input_modules.py`:

| The app's Qt | |
|---|---|
| 6.8 up to the last known good version | Works, with the defaults above |
| A newer Qt 6 | Off, whatever was chosen before. Can be switched on, which counts for that version and has to be repeated for the next one |
| Any other major version, or older than 6.8 | Doesn't work |

The module checks this too, because an app can move to a newer Qt while the plugin isn't
looking. The plugin writes the newest version it may run in to `qt-allowed`, next to it.

After a new Qt 6 release, test the module with it and raise `LAST_KNOWN_GOOD_QT`. Don't
build the module against a newer Qt than 6.8: it wouldn't load in older ones.

## Troubleshooting

Set `AUTOKBD_DEBUG=1` for the app and look at its stderr. For a Flatpak, add
`--env=AUTOKBD_DEBUG=1` after `run` in its launch options.

- `autokbd: not allowed in Qt …`: see [Qt versions](#qt-versions).
- No `autokbd: loaded`: the app didn't load the module. A browser that has moved to GTK 4
  needs a port of the GTK module.
- `autokbd: open …`, but no keyboard: the request didn't reach Steam. Check that the
  plugin is running, and its log in `~/homebrew/logs/decky-auto-keyboard`.

## Build

`scripts/build.sh` needs Node and podman, and writes `out/decky-auto-keyboard.zip`. To
release, bump `version` in `package.json`, commit, and run:

```bash
gh release create "v$(node -p 'require("./package.json").version')" out/decky-auto-keyboard.zip --generate-notes
```
