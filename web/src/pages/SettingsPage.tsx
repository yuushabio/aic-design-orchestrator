import { useEffect, useState } from "react";
import { RefreshCw } from "lucide-react";
import { api, useSettings } from "../store/settings";
import { useConfig } from "../store/config";
import { logUi } from "../store/console";
import { describeError } from "../lib/consoleLog";
import type { ConfigStatus } from "../api/types";
import { useDock } from "../store/dock";
import { applyTheme, readTheme, type Theme } from "../lib/theme";
import { Field, Fields, Notice, PageHeader, Section, TableWrap, ui } from "../components/ui";

const when = (epochSeconds: number | null | undefined): string => (epochSeconds ? new Date(epochSeconds * 1000).toLocaleString() : "-");

/** The server's project config: the files it reads, when, the last error, and a button to read them again now. */
export function ConfigSection() {
  const status = useConfig((s) => s.status);
  const apply = useConfig((s) => s.apply);
  const toast = useConfig((s) => s.toast);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState("");
  useEffect(() => {
    if (status === null) api.configStatus().then(apply, (e) => setFailed(describeError(e)));
  }, [status, apply]);

  const reload = async () => {
    setBusy(true); setFailed("");
    try {
      const r: ConfigStatus = await api.reloadConfig();
      apply(r);
      if (!r.reloaded && !r.error) {
        logUi("info", "Config reload: the files are unchanged");
        toast("info", "Config is already up to date");
      }
    } catch (e) { setFailed(describeError(e)); } finally { setBusy(false); }
  };

  return (
    <Section title="Server config" testId="config-section"
      aside={status && <span>version {status.version} - read {when(status.loaded_at)}</span>}>
      <div className={ui["muted"]}>
        The server re-reads these files by itself when one changes. Use the button to force it. Changes to <code>[server]</code> host, port or token need a restart.
      </div>
      {status && (
        <TableWrap>
          <table aria-label="config files">
            <thead><tr><th>File</th><th>State</th><th>Modified</th></tr></thead>
            <tbody>
              {status.layers.map((l) => (
                <tr key={l.path}>
                  <td className={ui["mono"]}>{l.path}</td>
                  <td>{l.active ? "in use" : l.exists ? "present" : "not present"}</td>
                  <td>{when(l.mtime)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableWrap>
      )}
      {status?.error && (
        <Notice tone="err" role="alert" testId="config-error">
          The last reload failed; the previous config stays active ({when(status.error_at)}).<br />
          <span className={ui["mono"]}>{status.error}</span>
        </Notice>
      )}
      {status && status.restart_required.length > 0 && (
        <Notice tone="warn" testId="config-restart">Needs a restart to take effect: {status.restart_required.join(", ")}.</Notice>
      )}
      {failed && <Notice tone="err" role="alert">{failed}</Notice>}
      <div className={ui["toolbar"]}>
        <button className="primary" disabled={busy} onClick={() => void reload()}><RefreshCw size={14} /> Reload config</button>
      </div>
    </Section>
  );
}

export function SettingsPage() {
  const { token, server, set } = useSettings();
  const [t, setT] = useState(token);
  const [s, setS] = useState(server);
  const [saved, setSaved] = useState(false);
  const [theme, setTheme] = useState<Theme>(readTheme);
  const resetDock = useDock((d) => d.reset);
  const [layoutReset, setLayoutReset] = useState(false);
  return (
    <div>
      <PageHeader title="Settings" meta={<span>Stored in this browser only.</span>} />
      <Section title="Connection">
        <Fields>
          <Field label="API token" htmlFor="set-token" help="Bearer token of a server started with a token; empty for none.">
            <input id="set-token" type="password" value={t} onChange={(e) => { setT(e.target.value); setSaved(false); }} autoComplete="off" />
          </Field>
          <Field label="Server URL" htmlFor="set-server" help="Leave empty to use the page's own origin.">
            <input id="set-server" type="text" placeholder="(same origin)" value={s} onChange={(e) => { setS(e.target.value); setSaved(false); }} />
          </Field>
        </Fields>
        <div className={ui["toolbar"]}>
          <button className="primary" onClick={() => { set({ token: t.trim(), server: s.trim() }); setSaved(true); }}>Save</button>
          {saved && <span className={ui["muted"]} role="status">Saved.</span>}
        </div>
      </Section>
      <ConfigSection />
      <Section title="Appearance">
        <Fields>
          <Field label="Theme" htmlFor="set-theme" help="System follows the operating system's light / dark setting.">
            <select id="set-theme" value={theme} onChange={(e) => { const v = e.target.value as Theme; setTheme(v); applyTheme(v); }}>
              <option value="system">System</option><option value="light">Light</option><option value="dark">Dark</option>
            </select>
          </Field>
        </Fields>
      </Section>
      <Section title="Workspace layout">
        <div className={ui["muted"]}>Panels (Layout, Netlist, Devices, Schematic, All, Console, Data) can be dragged between the left pane, the right pane and the bottom dock. Sizes and placement are kept in this browser.</div>
        <div className={ui["toolbar"]}>
          <button onClick={() => { resetDock(); setLayoutReset(true); }}>Reset layout</button>
          {layoutReset && <span className={ui["muted"]} role="status">Layout reset.</span>}
        </div>
      </Section>
      <Section title="Ops console">
        <div className={ui["muted"]}>Run any single operation directly, outside the design flow.</div>
        <div><a href="#/console">Open the ops console</a></div>
      </Section>
    </div>
  );
}
