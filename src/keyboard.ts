import { callable } from "@decky/api";
import { Router } from "@decky/ui";

/** Steam's own objects, as far as this plugin uses them. */
interface VirtualKeyboardManager {
  IsShowingVirtualKeyboard: {
    Value: boolean;
    Subscribe(callback: (showing: boolean) => void): { Unsubscribe(): void };
  };
  SetVirtualKeyboardHidden(): void;
  SetTextFieldLocation(x: number, y: number, width: number, height: number): void;
  SelectBestModalPosition(keyboard: HTMLElement): void;
}

interface SteamWindow {
  BrowserWindow: Window;
  MainRunningAppID: number;
  VirtualKeyboardManager: VirtualKeyboardManager;
}

declare const SteamClient: { URL: { ExecuteSteamURL(url: string): void } };

export type KeyboardRequest = [
  kind: "open" | "move",
  appId: number,
  x: number,
  y: number,
  width: number,
  height: number,
  screenWidth: number,
  screenHeight: number,
  /** Milliseconds since the mouse button went down, or -1 if it wasn't a click. */
  clickAge: number,
];

/** Keeps the pointer of an app where it is for a moment. */
const holdPointer = callable<[appId: number], void>("hold_pointer");

/*
 * Steam closes the keyboard when a button is pressed, and hands the controller back to the
 * app's layout at once. The app then gets the rest of the press: a click or a drag where its
 * pointer was, or "back". So keep the keyboard open until the button is released.
 *
 * If a finger is still on the trackpad, the pointer also jumps, because the layout takes the
 * distance from where it last saw the finger for a movement. So hold the pointer meanwhile.
 * See "Closing the keyboard" in the README.
 */

/** After the release. The trackpad's soft press, common in layouts, ends later than its click. */
const AFTER_RELEASE_MS = 150;
/** In case the release never arrives. */
const RELEASE_TIMEOUT_MS = 1000;
/** If a click gets through anyway: one this soon after closing isn't meant for the text field. */
const LEFTOVER_CLICK_MS = 700;

let watched: VirtualKeyboardManager | undefined;
let unwatch: (() => void) | undefined;
let closedAt = -Infinity;

function closeOnRelease(keyboard: VirtualKeyboardManager, view: Window, onClose: () => void): () => void {
  const hide = keyboard.SetVirtualKeyboardHidden;
  if (typeof hide !== "function") throw new Error("SetVirtualKeyboardHidden is gone");

  let pressed = false;
  let closing: ReturnType<typeof setTimeout> | undefined;

  const close = () => {
    clearTimeout(closing);
    closing = undefined;
    hide.call(keyboard);
  };
  const closeIn = (delay: number) => {
    clearTimeout(closing);
    closing = setTimeout(() => {
      close();
      onClose();
    }, delay);
  };
  const onDown = () => {
    pressed = true;
  };
  const onUp = () => {
    pressed = false;
    if (closing !== undefined) closeIn(AFTER_RELEASE_MS);
  };

  keyboard.SetVirtualKeyboardHidden = () => {
    if (!pressed || !keyboard.IsShowingVirtualKeyboard.Value) close();
    else if (closing === undefined) closeIn(RELEASE_TIMEOUT_MS);
  };
  const subscription = keyboard.IsShowingVirtualKeyboard.Subscribe((showing) => {
    pressed = false; // Steam's window doesn't get the release if the app has the controller by then
    if (!showing) closedAt = performance.now();
  });
  view.addEventListener("vgp_onbuttondown", onDown, true);
  view.addEventListener("vgp_onbuttonup", onUp, true);

  return () => {
    subscription.Unsubscribe();
    view.removeEventListener("vgp_onbuttondown", onDown, true);
    view.removeEventListener("vgp_onbuttonup", onUp, true);
    // Uncover the method of Steam's class again.
    delete (keyboard as Partial<VirtualKeyboardManager>).SetVirtualKeyboardHidden;
    if (closing !== undefined) close();
  };
}

function steamWindow(): SteamWindow | undefined {
  return Router.WindowStore?.GamepadUIMainWindowInstance as unknown as SteamWindow | undefined;
}

/** Follow Steam's keyboard. Safe to repeat, in case Steam replaced its window. */
export function watchKeyboard() {
  const steam = steamWindow();
  const keyboard = steam?.VirtualKeyboardManager;
  if (!keyboard || keyboard === watched) return;
  stopWatching();
  watched = keyboard;
  try {
    unwatch = closeOnRelease(keyboard, steam.BrowserWindow, () => void holdPointer(steam.MainRunningAppID));
  } catch (error) {
    // A Steam update changed its keyboard. Opening it doesn't depend on this.
    console.error("Auto Keyboard: can't control how the keyboard closes.", error);
  }
}

export function stopWatching() {
  unwatch?.();
  unwatch = watched = undefined;
}

/**
 * Open the keyboard for a text field, or move it if it's open and covers the field.
 * Steam shows it at the bottom or the top of the screen, whichever leaves the field clear.
 */
export function handleRequest(...request: KeyboardRequest) {
  const [kind, appId, x, y, width, height, screenWidth, screenHeight, clickAge] = request;
  const steam = steamWindow();
  if (!steam || !screenWidth || !screenHeight) return;
  watchKeyboard();

  const sinceClosing = performance.now() - closedAt - clickAge;
  if (kind === "open" && clickAge >= 0 && sinceClosing < LEFTOVER_CLICK_MS) {
    console.debug(`Auto Keyboard: ignored a click ${Math.round(sinceClosing)} ms after closing`);
    return;
  }

  // The app's screen and Steam's can differ in size, for example on an external display.
  const view = steam.BrowserWindow;
  const scaleX = (view.innerWidth * view.devicePixelRatio) / screenWidth;
  const scaleY = (view.innerHeight * view.devicePixelRatio) / screenHeight;
  const field = [x * scaleX, y * scaleY, width * scaleX, height * scaleY].map((n) => Math.max(0, Math.round(n)));

  if (kind === "open") {
    const [left, top, w, h] = field;
    // Steam ignores this if the keyboard is already open or another app is in front.
    SteamClient.URL.ExecuteSteamURL(
      `steam://open/keyboard?AppID=${appId}&XPosition=${left}&YPosition=${top}&Width=${w}&Height=${h}&Mode=0`,
    );
  }

  const keyboard = steam.VirtualKeyboardManager;
  if (keyboard?.IsShowingVirtualKeyboard?.Value && steam.MainRunningAppID === appId) {
    const element = view.document.querySelector<HTMLElement>('[role="grid"]');
    if (!element) return;
    keyboard.SetTextFieldLocation(field[0], field[1], field[2], field[3]);
    keyboard.SelectBestModalPosition(element);
  }
}
