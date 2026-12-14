import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ConfigStatus } from "../api/types";
import { configChanged, configEvent, layerNames } from "../lib/configWatch";

const status = (over: Partial<ConfigStatus> = {}): ConfigStatus => ({
  layers: [
    { path: "/home/u/.config/aicdo/config.toml", exists: false, active: false, mtime: null },
    { path: "/p/aicdo.toml", exists: true, active: true, mtime: 1_700_000_000 },
  ],
  version: 1, loaded_at: 1_700_000_100, error: null, error_at: null, reloaded: false, restart_required: [], ...over,
});

const mocks = vi.hoisted(() => ({ configStatus: vi.fn(), reloadConfig: vi.fn() }));
vi.mock("../store/settings", () => ({
  api: mocks,
  useSettings: () => ({ token: "", server: "", set: () => undefined }),
}));

import { ConfigSection } from "../pages/SettingsPage";
import { useConfig } from "../store/config";
import { useConsole } from "../store/console";
import { Toasts } from "../components/Toasts";

beforeEach(() => {
  mocks.configStatus.mockReset().mockResolvedValue(status());
  mocks.reloadConfig.mockReset();
  act(() => { useConfig.setState({ status: null, epoch: 0, toasts: [] }); useConsole.getState().clear(); });
});

describe("config watch logic", () => {
  it("tells a reload, a failure and a recovery apart", () => {
    const a = status();
    expect(configEvent(null, a)).toBeNull();
    expect(configEvent(a, status())).toBeNull();
    const reloaded = configEvent(a, status({ version: 2 }));
    expect(reloaded?.level).toBe("info");
    expect(reloaded?.text).toContain("aicdo.toml");
    const failed = configEvent(a, status({ error: "config error in /p/aicdo.toml line 2, column 1: bad" }));
    expect(failed?.level).toBe("error");
    expect(failed?.text).toContain("line 2, column 1");
    const sameError = status({ error: "config error in /p/aicdo.toml line 2, column 1: bad" });
    expect(configEvent(sameError, sameError)).toBeNull(); // no repeat while it stays broken
    expect(configEvent(sameError, status())?.text).toMatch(/valid again/);
    expect(configChanged(a, status({ version: 2 }))).toBe(true);
    expect(configChanged(a, status({ error: "x" }))).toBe(false);
    expect(layerNames(a)).toBe("aicdo.toml");
  });
});

describe("Settings > Server config", () => {
  it("lists the layers and reloads on the button, logging and toasting the change", async () => {
    mocks.reloadConfig.mockResolvedValue(status({ version: 2, reloaded: true }));
    render(<><ConfigSection /><Toasts /></>);
    const table = await screen.findByRole("table", { name: "config files" });
    expect(table).toHaveTextContent("/p/aicdo.toml");
    expect(table).toHaveTextContent("in use");
    expect(table).toHaveTextContent("not present");
    await userEvent.click(screen.getByRole("button", { name: /Reload config/ }));
    await waitFor(() => expect(mocks.reloadConfig).toHaveBeenCalled());
    await waitFor(() => expect(useConfig.getState().epoch).toBe(1));
    expect(await screen.findByRole("status")).toHaveTextContent(/Config reloaded/);
    expect(useConsole.getState().entries.some((e) => e.level === "info" && /Config reloaded/.test(e.text))).toBe(true);
  });

  it("shows the error of a failed reload, with file, line and column, and warns", async () => {
    const msg = "config error in /p/aicdo.toml line 3, column 7: Invalid statement";
    mocks.reloadConfig.mockResolvedValue(status({ error: msg, error_at: 1_700_000_200 }));
    render(<><ConfigSection /><Toasts /></>);
    await screen.findByRole("table", { name: "config files" });
    await userEvent.click(screen.getByRole("button", { name: /Reload config/ }));
    expect(await screen.findByTestId("config-error")).toHaveTextContent("line 3, column 7");
    expect((await screen.findAllByRole("alert")).length).toBeGreaterThanOrEqual(2); // the notice and the toast
    expect(useConsole.getState().entries.some((e) => e.level === "error" && e.text.includes("line 3, column 7"))).toBe(true);
    expect(useConfig.getState().epoch).toBe(0); // nothing to refetch: the old config stays
  });

  it("says when nothing changed and names settings that need a restart", async () => {
    mocks.configStatus.mockResolvedValue(status({ restart_required: ["[server] port"] }));
    mocks.reloadConfig.mockResolvedValue(status({ restart_required: ["[server] port"] }));
    render(<><ConfigSection /><Toasts /></>);
    expect(await screen.findByTestId("config-restart")).toHaveTextContent("[server] port");
    await userEvent.click(screen.getByRole("button", { name: /Reload config/ }));
    expect(await screen.findByText("Config is already up to date")).toBeInTheDocument();
  });
});
