/** Steam's own objects, as far as this plugin uses them. */
interface AppDetails {
  strShortcutLaunchOptions?: string;
}

declare const SteamClient: {
  Apps: {
    RegisterForAppDetails(appId: number, callback: (details: AppDetails) => void): { unregister(): void };
    SetShortcutLaunchOptions(appId: number, options: string): void;
  };
};

export interface Shortcut {
  appId: number;
  pluginPath: string;
}

const COMMAND = "%command%";

/** This plugin's setting, for any folder it has used. */
const SETTING = /QT_PLUGIN_PATH="[^"]*\/auto-keyboard\/[^"]*" /g;

/** Launch options with the plugin path added or taken out, and everything else kept. */
export function withPluginPath(options: string, pluginPath: string, enabled: boolean): string {
  const setting = `QT_PLUGIN_PATH="${pluginPath}" `;
  const rest = options.replace(SETTING, "");
  if (enabled) return setting + (rest.includes(COMMAND) ? rest : `${COMMAND} ${rest}`.trim());
  if (rest === options) return options;
  return rest.startsWith(COMMAND) ? rest.slice(COMMAND.length).trim() : rest;
}

function launchOptions(appId: number): Promise<string> {
  return new Promise((resolve, reject) => {
    const timeout = setTimeout(() => reject(new Error("Steam didn't return the launch options")), 5000);
    const registration = SteamClient.Apps.RegisterForAppDetails(appId, (details) => {
      clearTimeout(timeout);
      setTimeout(() => registration.unregister());
      resolve(details.strShortcutLaunchOptions ?? "");
    });
  });
}

export async function setUpShortcut({ appId, pluginPath }: Shortcut, enabled: boolean) {
  const current = await launchOptions(appId);
  const wanted = withPluginPath(current, pluginPath, enabled);
  if (wanted !== current) SteamClient.Apps.SetShortcutLaunchOptions(appId, wanted);
}
