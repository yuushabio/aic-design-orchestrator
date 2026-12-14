import { backendTitle } from "../lib/backendTitle";
import type { ReactNode } from "react";
import type { ActionStatus, BackendCompat } from "../api/types";
import { isPdkReason } from "../lib/pdk";
import { Badge, Disclosure, Field } from "./ui";
import css from "./PluginPicker.module.css";

/** Option text of a backend: name, what it does first, or why it cannot run. */
export function backendOptionLabel(b: BackendCompat): string {
  return `${backendTitle(b.backend)}${b.template_driven ? " (template-driven)" : ""}${b.devices_from ? ` (devices from ${b.devices_from})` : ""}${b.needs_export ? " (exports first)" : ""}${b.uses_library ? " (uses device library)" : ""}${b.recreates_cell ? " (rebuilds cell first)" : ""}${b.placement_from ? " (routes the current placement)" : ""}${b.ok ? "" : ` - unavailable: ${b.reason}`}`;
}

/**
 * The "default" option: the project default backend with its notes ("default: klayout (exports first)"); that
 * backend is then not listed a second time. "default (auto)" when no default is configured.
 */
export function defaultOptionLabel(act: Pick<ActionStatus, "default_backend" | "backends">): string {
  if (!act.default_backend) return "default (auto)";
  const b = act.backends.find((x) => x.backend === act.default_backend);
  return `default: ${b ? backendOptionLabel(b) : backendTitle(act.default_backend)}`;
}

/**
 * Backend choice of a stage action: select (with compatibility notes; template-driven backends, which work from one of
 * their generator templates instead of the netlist, are marked), the reason line with an optional `note` after it
 * (From template: how many templates the backend has), and the unavailable ones with why.
 */
export function BackendField({ act, value, onChange, chosen, note }: {
  act: ActionStatus; value: string; onChange: (b: string) => void; chosen: BackendCompat | undefined; note?: ReactNode;
}) {
  const unavailable = act.backends.filter((b) => !b.ok);
  const reason = chosen ? chosen.reason : act.backends.length === 0 ? "No backend provides this action." : "The first usable backend is chosen automatically.";
  const help = note ? <>{reason.replace(/\.$/, "")}. <span data-testid="backend-note">{note}</span></> : reason;
  return (
    <>
      <Field label="Backend" htmlFor="stage-backend" help={help}>
        <select id="stage-backend" value={value} aria-label="backend" onChange={(e) => onChange(e.target.value)}>
          <option value="">{defaultOptionLabel(act)}</option>
          {act.backends.filter((b) => b.backend !== act.default_backend || value === b.backend).map((b) => (
            <option key={b.backend} value={b.backend} disabled={!b.ok} title={b.reason}>{backendOptionLabel(b)}</option>
          ))}
        </select>
      </Field>
      {unavailable.length > 0 && (
        <div className={css["indent"]}>
          <Disclosure summary="Unavailable backends " count={`(${unavailable.length})`}>
            <ul className={css["reasons"]} aria-label="unavailable backends">
              {unavailable.map((b) => (
                <li key={b.backend} title={b.reason} data-reason={isPdkReason(b.reason) ? "pdk" : "other"}>
                  <b>{backendTitle(b.backend)}</b>: {b.reason}{isPdkReason(b.reason) && <> <Badge tone="warn">process</Badge></>}
                </li>
              ))}
            </ul>
          </Disclosure>
        </div>
      )}
    </>
  );
}
