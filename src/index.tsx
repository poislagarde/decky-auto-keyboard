import { addEventListener, callable, definePlugin, removeEventListener } from "@decky/api";
import { Field, PanelSection, PanelSectionRow, ToggleField, staticClasses, useQuickAccessVisible } from "@decky/ui";
import { useEffect, useState } from "react";
import { FaKeyboard } from "react-icons/fa";
import { KeyboardRequest, handleRequest, stopWatching, watchKeyboard } from "./keyboard";
import { Shortcut, setUpShortcut } from "./shortcuts";

const GROUPS = {
  web: "Browsers and web apps",
  qt: "Other apps",
  native: "SteamOS apps",
  emulator: "Emulators",
  gtk: "May not work",
};

interface App {
  id: string;
  name: string;
  group: keyof typeof GROUPS;
  enabled: boolean;
  needsRestart: boolean;
  /** Set if the app uses a newer Qt than the plugin was tested with. */
  untestedQt: string | null;
  error: string | null;
  shortcut: Shortcut | null;
}

const fetchApps = callable<[], App[]>("get_apps");
const saveEnabled = callable<[appId: string, enabled: boolean], App[]>("set_enabled");

/** The backend can't change launch options, so bring them in line with its answer here. */
async function withShortcuts(result: Promise<App[]>): Promise<App[]> {
  const apps = await result;
  for (const app of apps) if (app.shortcut) await setUpShortcut(app.shortcut, app.enabled);
  return apps;
}

const getApps = () => withShortcuts(fetchApps());
const setEnabled = (appId: string, enabled: boolean) => withShortcuts(saveEnabled(appId, enabled));

function note(app: App): string | undefined {
  if (app.error) return `Couldn't set it up: ${app.error}`;
  const notes = [];
  if (app.untestedQt) notes.push(`Not tested with Qt ${app.untestedQt}. If the app misbehaves, turn this off.`);
  if (app.needsRestart) notes.push("Restart the app to apply.");
  return notes.join(" ") || undefined;
}

function Content() {
  const [apps, setApps] = useState<App[]>();
  const [error, setError] = useState<string>();
  const visible = useQuickAccessVisible();

  const show = (result: Promise<App[]>) =>
    result.then(
      (list) => {
        setApps(list);
        setError(undefined);
      },
      (reason) => setError(String(reason?.message ?? reason)),
    );

  useEffect(() => {
    if (visible) show(getApps());
  }, [visible]);

  const toggle = (app: App) => (
    <PanelSectionRow key={app.id}>
      <ToggleField
        label={app.name}
        description={note(app)}
        checked={app.enabled}
        onChange={(enabled) => {
          setApps((all) => all?.map((other) => (other.id === app.id ? { ...other, enabled } : other)));
          show(setEnabled(app.id, enabled));
        }}
      />
    </PanelSectionRow>
  );

  return (
    <>
      <PanelSection>
        <PanelSectionRow>
          <Field
            description={
              error
                ? `Something went wrong: ${error}`
                : "Opens the Steam keyboard when you tap or click a text field in these apps."
            }
            bottomSeparator="none"
          />
        </PanelSectionRow>
      </PanelSection>
      {apps && !apps.length && (
        <PanelSection>
          <PanelSectionRow>
            <Field description="No supported apps are installed." bottomSeparator="none" />
          </PanelSectionRow>
        </PanelSection>
      )}
      {Object.entries(GROUPS).map(([group, title]) => {
        const members = apps?.filter((app) => app.group === group);
        return members?.length ? (
          <PanelSection key={group} title={title}>
            {members.map(toggle)}
          </PanelSection>
        ) : null;
      })}
    </>
  );
}

export default definePlugin(() => {
  const listener = addEventListener<KeyboardRequest>("keyboard_request", handleRequest);
  watchKeyboard();
  // An app can have been switched off since the last time, by a Qt update.
  getApps().catch((reason) => console.error("Auto Keyboard: couldn't check the launch options", reason));
  return {
    name: "Auto Keyboard",
    titleView: <div className={staticClasses.Title}>Auto Keyboard</div>,
    content: <Content />,
    icon: <FaKeyboard />,
    onDismount() {
      removeEventListener("keyboard_request", listener);
      stopWatching();
    },
  };
});
