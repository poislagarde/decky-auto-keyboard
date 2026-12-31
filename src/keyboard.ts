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
  kind: "open" | "move" | "close",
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

/** Keeps the pointer of an app where it is for a moment. Resolves as soon as it's held. */
const holdPointer = callable<[appId: number], void>("hold_pointer");
/** What a finger does. x and y are parts of the screen, from 0 to 1. */
type TouchChange = [kind: "press" | "move" | "lift", finger: number, x: number, y: number];
/** Touches an app that Steam's keyboard is open over. */
const touch = callable<[appId: number, changes: TouchChange[]], void>("touch");

/*
 * Steam closes the keyboard when a button is pressed, and hands the controller back to the
 * app's layout at once. The app then gets the rest of the press: a click or a drag where its
 * pointer was, or "back". So keep the keyboard open until the button is released.
 *
 * If a finger is still on the trackpad, the pointer also jumps, because the layout takes the
 * distance from where it last saw the finger for a movement. And even if it doesn't jump, the
 * app is told where it is, which is enough for Chrome to close its Cut/Copy/Paste menu. So hold
 * the pointer meanwhile.
 *
 * While the keyboard is open, Steam's window takes all touches and ignores those outside the
 * keyboard. So pass those on to the app.
 *
 * See "Closing the keyboard" and "Touching the app" in the README.
 */

/** After the release. The trackpad's soft press, common in layouts, ends later than its click. */
const AFTER_RELEASE_MS = 150;
/** In case the release never arrives. */
const RELEASE_TIMEOUT_MS = 1000;
/** If a click gets through anyway: one this soon after closing isn't meant for the text field. */
const LEFTOVER_CLICK_MS = 700;
/** Steam opens the keyboard this soon after a request, if it does. */
const OPENING_MS = 2000;
/** In case the backend doesn't answer. */
const HOLD_TIMEOUT_MS = 200;
const TOUCH_TIMEOUT_MS = 1500;
/** Fingers that the backend can tell apart. */
const MAX_FINGERS = 10;
/** In CSS pixels. A finger that comes down this close to the keyboard was probably meant for a key. */
const KEYBOARD_MARGIN = 12;

let watched: VirtualKeyboardManager | undefined;
let unwatch: (() => void) | undefined;
let closedAt = -Infinity;
/** The app that this plugin opened the keyboard for, while it's open. */
let openFor: number | undefined;
let requested = { appId: 0, at: -Infinity };
/** Lifts the fingers that are passed on. Resolves when the app has got everything. */
let letGo = async () => {};

const atMost = (ms: number, promise: Promise<unknown>) =>
  Promise.race([promise, new Promise((resolve) => setTimeout(resolve, ms))]).catch((error) =>
    console.error("Auto Keyboard:", error),
  );

function keyboardElement(view: Window): HTMLElement | null {
  return view.document.querySelector<HTMLElement>('[role="grid"]');
}

/** Take over how the keyboard closes. Returns how to undo that. */
function controlClosing(keyboard: VirtualKeyboardManager, steam: SteamWindow): () => void {
  const hide = keyboard.SetVirtualKeyboardHidden;
  if (typeof hide !== "function") throw new Error("SetVirtualKeyboardHidden is gone");

  const view = steam.BrowserWindow;
  let pressed = false;
  let waiting: ReturnType<typeof setTimeout> | undefined; // for the release
  let closing = false;

  const close = async () => {
    clearTimeout(waiting);
    waiting = undefined;
    closing = true;
    // Steam changes the focus too when it closes the keyboard, so don't be in the middle of that.
    await atMost(TOUCH_TIMEOUT_MS, letGo());
    if (closing && steam.MainRunningAppID) await atMost(HOLD_TIMEOUT_MS, holdPointer(steam.MainRunningAppID));
    if (!closing) return; // undone meanwhile
    closing = false;
    hide.call(keyboard);
  };
  const closeIn = (delay: number) => {
    clearTimeout(waiting);
    waiting = setTimeout(close, delay);
  };
  const onDown = () => {
    pressed = true;
  };
  const onUp = () => {
    pressed = false;
    if (waiting !== undefined) closeIn(AFTER_RELEASE_MS);
  };

  keyboard.SetVirtualKeyboardHidden = () => {
    if (closing || waiting !== undefined) return;
    if (!keyboard.IsShowingVirtualKeyboard.Value) hide.call(keyboard);
    else if (pressed) closeIn(RELEASE_TIMEOUT_MS);
    // Steam's own text fields close and open it in one go. Don't get in between.
    else if (openFor === undefined) hide.call(keyboard);
    else void close();
  };
  const subscription = keyboard.IsShowingVirtualKeyboard.Subscribe((showing) => {
    pressed = false; // Steam's window doesn't get the release if the app has the controller by then
    openFor = showing && performance.now() - requested.at < OPENING_MS ? requested.appId : undefined;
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
    clearTimeout(waiting);
    if (closing || waiting !== undefined) hide.call(keyboard);
    closing = false;
  };
}

/** Pass fingers that come down outside the keyboard on to the app. Returns how to undo that. */
function passTouches(keyboard: VirtualKeyboardManager, view: Window): () => void {
  const fingers = new Map<number, number>(); // the browser's number of a finger: ours
  let app = 0;
  let waiting: TouchChange[] = [];
  let sending: Promise<void> | undefined;

  // One call at a time, which keeps them in order. Meanwhile, moves of a finger replace each other.
  const send = async () => {
    while (waiting.length) {
      const changes = waiting;
      waiting = [];
      await atMost(TOUCH_TIMEOUT_MS, touch(app, changes));
    }
    sending = undefined;
  };
  const add = (kind: TouchChange[0], finger: number, x = 0, y = 0) => {
    const last = waiting.filter((change) => change[1] === finger).pop();
    if (kind === "move" && last?.[0] === "move") last.splice(2, 2, x, y);
    else waiting.push([kind, finger, x, y]);
    sending ??= send();
  };
  const isOutside = ({ clientX: x, clientY: y }: Touch) => {
    const box = keyboardElement(view)?.getBoundingClientRect();
    if (!box) return false;
    return Math.max(box.left - x, x - box.right, box.top - y, y - box.bottom) > KEYBOARD_MARGIN;
  };

  const onStart = (event: TouchEvent) => {
    const touches = [...event.changedTouches];
    if (openFor === undefined || !touches.every(isOutside)) return;
    event.preventDefault(); // or Steam's page scrolls, and stops reporting where the finger is
    app = openFor;
    for (const { identifier, clientX, clientY } of touches) {
      const used = new Set(fingers.values());
      const free = Array.from({ length: MAX_FINGERS }, (_, finger) => finger).find((finger) => !used.has(finger));
      if (free === undefined) continue;
      fingers.set(identifier, free);
      add("press", free, clientX / view.innerWidth, clientY / view.innerHeight);
    }
  };
  const onMove = (event: TouchEvent) => {
    for (const { identifier, clientX, clientY } of event.changedTouches) {
      const finger = fingers.get(identifier);
      if (finger === undefined) continue;
      event.preventDefault();
      add("move", finger, clientX / view.innerWidth, clientY / view.innerHeight);
    }
  };
  const onEnd = (event: TouchEvent) => {
    for (const { identifier } of event.changedTouches) {
      const finger = fingers.get(identifier);
      if (finger === undefined) continue;
      event.preventDefault();
      fingers.delete(identifier);
      add("lift", finger);
    }
  };

  letGo = async () => {
    for (const finger of fingers.values()) add("lift", finger);
    fingers.clear();
    await sending;
  };

  // Only while it's open: Steam's pages scroll less smoothly with listeners that can prevent it.
  const listeners = { touchstart: onStart, touchmove: onMove, touchend: onEnd, touchcancel: onEnd };
  const options = { capture: true, passive: false };
  const stopListening = () => {
    for (const [name, listener] of Object.entries(listeners)) {
      view.removeEventListener(name, listener as EventListener, options);
    }
  };
  const listen = () => {
    for (const [name, listener] of Object.entries(listeners)) {
      view.addEventListener(name, listener as EventListener, options);
    }
  };
  const subscription = keyboard.IsShowingVirtualKeyboard.Subscribe((showing) => {
    if (showing) return listen();
    stopListening();
    void letGo();
  });
  if (keyboard.IsShowingVirtualKeyboard.Value) listen();

  return () => {
    subscription.Unsubscribe();
    stopListening();
    void letGo();
    letGo = async () => {};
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
    const undo = [controlClosing(keyboard, steam), passTouches(keyboard, steam.BrowserWindow)];
    unwatch = () => undo.forEach((step) => step());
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
 * Or close it, when a tap left no text field with the focus.
 */
export function handleRequest(...request: KeyboardRequest) {
  const [kind, appId, x, y, width, height, screenWidth, screenHeight, clickAge] = request;
  const steam = steamWindow();
  if (!steam) return;
  watchKeyboard();

  if (kind === "close") {
    // Not if it was opened by hand, or for another app.
    if (openFor === appId) steam.VirtualKeyboardManager?.SetVirtualKeyboardHidden?.();
    return;
  }
  if (!screenWidth || !screenHeight) return;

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
    requested = { appId, at: performance.now() };
    const [left, top, w, h] = field;
    // Steam ignores this if the keyboard is already open or another app is in front.
    SteamClient.URL.ExecuteSteamURL(
      `steam://open/keyboard?AppID=${appId}&XPosition=${left}&YPosition=${top}&Width=${w}&Height=${h}&Mode=0`,
    );
  }

  const keyboard = steam.VirtualKeyboardManager;
  if (keyboard?.IsShowingVirtualKeyboard?.Value && steam.MainRunningAppID === appId) {
    const element = keyboardElement(view);
    if (!element) return;
    keyboard.SetTextFieldLocation(field[0], field[1], field[2], field[3]);
    keyboard.SelectBestModalPosition(element);
  }
}
