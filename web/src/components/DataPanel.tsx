import { useState } from "react";
import { Copy } from "lucide-react";
import type { DeviceRow } from "../api/types";
import { deviceKind } from "../lib/devices";
import { fmtValue, formatSize, scalarFields } from "../lib/format";
import type { JobData } from "../lib/useJobData";
import { findParam, showParam, type NetlistModel } from "./NetlistEditor";
import { Disclosure, Empty, SubHead, TableWrap, ui } from "./ui";
import css from "./DataPanel.module.css";

/**
 * Structured inspector of the stage's data: result metrics, outputs, the raw request / result as collapsible trees,
 * the netlist's devices and the device picked in the schematic or device table.
 */
export function DataPanel({ data, netlist }: { data: JobData | null; netlist: NetlistModel | null }) {
  const job = data?.job ?? null;
  const result = job?.result ?? null;
  const metrics = (result && typeof result["metrics"] === "object" && result["metrics"] ? result["metrics"] : {}) as Record<string, unknown>;
  const fields = scalarFields(result, ["messages"]);
  const sel = netlist?.selected
    ? netlist.devices.find((d) => d.name.toLowerCase() === netlist.selected!.name.toLowerCase() && (netlist.scopes <= 1 || d.scope.toLowerCase() === netlist.selected!.scope.toLowerCase()))
    : undefined;
  const devices = netlist?.devices ?? [];
  const empty = !job && devices.length === 0;

  return (
    <div className={css["data"]} data-testid="data-panel">
      {netlist?.fileName && <div aria-label="netlist file">Netlist: <span className={ui["mono"]}>{netlist.fileName}</span></div>}
      {sel && <Selected device={sel} />}
      {empty && <Empty>Nothing to inspect yet. Run this stage, or pick a job in the history, to see its metrics, outputs and raw request / result here.</Empty>}

      {job && (
        <section aria-label="result">
          <SubHead>Result <span className={ui["muted"]}>job <span className={ui["mono"]}>{job.id}</span> - {job.state}</span></SubHead>
          <KeyValues label="result fields" rows={[["op", job.op], ["backend", job.backend], ...fields]} />
          {Object.keys(metrics).length > 0 && (
            <>
              <SubHead>Metrics</SubHead>
              <KeyValues label="metrics" rows={Object.entries(metrics)} />
            </>
          )}
        </section>
      )}

      {data && data.artifacts.length > 0 && (
        <section aria-label="outputs table">
          <SubHead>Outputs <span className={ui["muted"]}>({data.artifacts.length})</span></SubHead>
          <TableWrap>
            <table aria-label="output files">
              <thead><tr><th>Name</th><th className={ui["num"]}>Size</th></tr></thead>
              <tbody>
                {data.artifacts.map((a) => <tr key={a.name}><td className={ui["mono"]}>{a.name}</td><td className={`${ui["num"]} ${ui["mono"]}`}>{formatSize(a.size)}</td></tr>)}
              </tbody>
            </table>
          </TableWrap>
        </section>
      )}

      {devices.length > 0 && (
        <Disclosure summary="Devices " count={`(${devices.length})`}>
          <DeviceList devices={devices} />
        </Disclosure>
      )}

      {job && (
        <>
          <Disclosure summary="Request">
            <JsonView value={job.request} />
          </Disclosure>
          {result && (
            <Disclosure summary="Raw result">
              <JsonView value={result} />
            </Disclosure>
          )}
        </>
      )}
    </div>
  );
}

function KeyValues({ rows, label }: { rows: Array<[string, unknown]>; label: string }) {
  return (
    <TableWrap>
      <table className={css["kv"]} aria-label={label}>
        <tbody>
          {rows.map(([k, v]) => <tr key={k}><td>{k}</td><td className={ui["mono"]}>{fmtValue(v)}</td></tr>)}
        </tbody>
      </table>
    </TableWrap>
  );
}

function Selected({ device }: { device: DeviceRow }) {
  return (
    <section aria-label="selected device">
      <SubHead>Selected device <span className={ui["mono"]}>{device.name}</span></SubHead>
      <KeyValues label="device properties" rows={[
        ["kind", deviceKind(device)], ["scope", device.scope || "(top level)"], ["terminals", device.terminals.join(" ")],
        ["model", device.model ?? "-"], ["line", device.line], ...Object.entries(device.params),
      ]} />
    </section>
  );
}

function DeviceList({ devices }: { devices: DeviceRow[] }) {
  return (
    <TableWrap>
      <table aria-label="device list">
        <thead><tr><th>Name</th><th>Kind</th><th>Model</th><th>W</th><th>L</th><th>Value</th></tr></thead>
        <tbody>
          {devices.map((d) => (
            <tr key={`${d.scope}/${d.name}`}>
              <td className={ui["mono"]}>{d.name}</td><td>{deviceKind(d)}</td><td className={ui["mono"]}>{d.model ?? ""}</td>
              {["w", "l", "value"].map((c) => <td key={c} className={ui["mono"]}>{showParam(findParam(d.params, c)?.[1])}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </TableWrap>
  );
}

/** A JSON value as a collapsible tree, with a copy button for the pretty-printed text. */
export function JsonView({ value }: { value: unknown }) {
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try { await navigator.clipboard.writeText(JSON.stringify(value, null, 2)); setCopied(true); setTimeout(() => setCopied(false), 1200); } catch { /* clipboard blocked */ }
  };
  return (
    <div className={css["json"]}>
      <button className="small" onClick={() => void copy()}><Copy size={13} /> {copied ? "Copied" : "Copy JSON"}</button>
      <div className={css["tree"]} role="tree" aria-label="json"><JsonNode value={value} depth={0} /></div>
    </div>
  );
}

const MAX_CHILDREN = 200;

function Leaf({ value }: { value: unknown }) {
  const kind = value === null ? "null" : typeof value;
  return <span className={css[`v_${kind}`]}>{kind === "string" ? JSON.stringify(value) : String(value)}</span>;
}

function JsonNode({ name, value, depth }: { name?: string; value: unknown; depth: number }) {
  const label = name !== undefined ? <span className={css["key"]}>{name}: </span> : null;
  if (value === null || typeof value !== "object") return <div className={css["row"]}>{label}<Leaf value={value} /></div>;
  const entries = Array.isArray(value) ? value.map((v, i) => [String(i), v] as const) : Object.entries(value);
  const open = Array.isArray(value) ? "[" : "{";
  const close = Array.isArray(value) ? "]" : "}";
  if (entries.length === 0) return <div className={css["row"]}>{label}<span className={css["v_null"]}>{open}{close}</span></div>;
  return (
    <details open={depth < 1} className={css["node"]}>
      <summary>{label}{open}<span className={css["count"]}> {entries.length} {Array.isArray(value) ? "items" : "keys"} </span>{close}</summary>
      <div className={css["children"]}>
        {entries.slice(0, MAX_CHILDREN).map(([k, v]) => <JsonNode key={k} name={k} value={v} depth={depth + 1} />)}
        {entries.length > MAX_CHILDREN && <div className={ui["muted"]}>... {entries.length - MAX_CHILDREN} more</div>}
      </div>
    </details>
  );
}
