import { create } from "zustand";
import { createClient } from "../api/client";
import { describeError } from "../lib/consoleLog";
import { logUi } from "./console";

const K_TOKEN = "aicdo.token";
const K_SERVER = "aicdo.server";

function read(k: string): string {
  try { return localStorage.getItem(k) ?? ""; } catch { return ""; }
}
function write(k: string, v: string): void {
  try { if (v) localStorage.setItem(k, v); else localStorage.removeItem(k); } catch { /* ignore */ }
}

type SettingsState = {
  token: string;
  server: string;
  set: (p: { token?: string; server?: string }) => void;
};

export const useSettings = create<SettingsState>((set) => ({
  token: read(K_TOKEN),
  server: read(K_SERVER),
  set: (p) => {
    if (p.token !== undefined) write(K_TOKEN, p.token);
    if (p.server !== undefined) write(K_SERVER, p.server);
    set(p);
  },
}));

/** Shared client that always reads the current settings. */
export const api = createClient({
  getToken: () => useSettings.getState().token,
  getBase: () => useSettings.getState().server,
  onError: ({ method, path, error }) => logUi("error", `${method} /${path}: ${describeError(error)}`),
});
