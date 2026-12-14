import { backendTitle } from "../lib/backendTitle";
import { useEffect, useMemo, useRef, useState } from "react";
import { fetchSimSources, type ExtractMode, type SimSources } from "../api/sim";
import type { RenderInfo } from "../api/renders";
import { choiceOf, layoutPicks, usableBackends, type SimSource } from "../lib/simSource";
import { describeError } from "../lib/consoleLog";
import { useJobRevs } from "../lib/designContext";
import { PathField } from "./PathField";
import { useRenders } from "./RenderPanel";
import { Field } from "./ui";
import css from "./SimEditor.module.css";
import setup from "./SimSetup.module.css";

const KINDS = [
  ["design", "Design netlist"],
  ["file", "Another SPICE file"],
  ["layout", "Layout"],
] as const;
const HELP = {
  design: "The netlist of the design.",
  file: "Any SPICE file, hand written or extracted.",
  layout: "A layout from Cell creation, Placing or Routing: it is extracted first, then simulated with the same testbench.",
} as const;

/**
 * What is simulated. The design's netlist (the Netlist stage's), any SPICE file, or a layout made by Cell creation,
 * Placing or Routing. A layout is extracted first (devices only, or with parasitics) and the testbench then runs on the
 * extracted netlist. What cannot be done is greyed out with the reason.
 */
export function SimSourcePicker({ design, version, hasLayout, value, onChange, onSources }: {
  design: string;
  /** Changes when the design changes, so the render lists reload. */
  version: string | undefined;
  hasLayout: boolean;
  value: SimSource;
  onChange: (s: SimSource) => void;
  /** Reports the server's extraction answer for the picked layout (null when the source is not a layout). */
  onSources?: (s: SimSources | null) => void;
}) {
  const cell = useRenders(design, "cell", version).data;
  const placing = useRenders(design, "placing", version).data;
  const routing = useRenders(design, "routing", version).data;
  const picks = useMemo(() => {
    const flat = (d: typeof cell): RenderInfo[] => d?.backends.flatMap((b) => b.renders) ?? [];
    return layoutPicks({ cell: flat(cell), placing: flat(placing), routing: flat(routing) }, hasLayout);
  }, [cell, placing, routing, hasLayout]);

  // a DRC, LVS or extraction finishing elsewhere (another stage, the CLI) changes what the layout can be extracted with
  const { doneRev } = useJobRevs();
  const layoutJob = value.kind === "layout" ? value.job : undefined;
  const isLayout = value.kind === "layout";
  const [sources, setSources] = useState<SimSources | null>(null);
  const [err, setErr] = useState("");
  const asked = useRef("");
  useEffect(() => {
    if (!isLayout || layoutJob === undefined) { setSources(null); setErr(""); onSources?.(null); return; }
    let alive = true;
    const key = `${design}|${layoutJob}`;
    if (asked.current !== key) { setSources(null); onSources?.(null); }  // another layout: not the old answer meanwhile
    asked.current = key;
    setErr("");
    fetchSimSources(design, layoutJob).then(
      (s) => { if (alive) { setSources(s); onSources?.(s); } },
      (e: unknown) => { if (alive) setErr(describeError(e)); },
    );
    return () => { alive = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [design, isLayout, layoutJob, version, doneRev]);

  const setKind = (kind: string) => {
    if (kind === "design") onChange({ kind: "design" });
    else if (kind === "file") onChange({ kind: "file", path: "", top: "" });
    else onChange({ kind: "layout", job: null, mode: "devices", backend: "" });
  };
  const noLayoutWhy = picks.every((p) => !p.ok) ? "The design has no layout yet: run Cell creation first." : "";
  const lay = value.kind === "layout" ? value : null;

  return (
    <div data-testid="sim-source">
      <div className={setup["seg"]} role="radiogroup" aria-label="what is simulated" data-testid="sim-source-kind">
        {KINDS.map(([k, label]) => {
          const off = k === "layout" && noLayoutWhy !== "";
          return (
            <button key={k} type="button" role="radio" aria-checked={value.kind === k} disabled={off} title={off ? noLayoutWhy : HELP[k]}
              onClick={() => setKind(k)}>{label}</button>
          );
        })}
      </div>
      {noLayoutWhy && <div className={setup["hint"]} role="note">{noLayoutWhy}</div>}

      {value.kind === "file" && <>
        <Field label="SPICE file" htmlFor="sim-netlist" help="An extracted or hand written netlist. Browse for it or upload it.">
          <PathField id="sim-netlist" field="simulation netlist" value={value.path}
            spec={{ kind: "file", accept: [".sp", ".spice", ".cir", ".cdl", ".net"] }}
            placeholder="/path/to/netlist.cir" onChange={(path) => onChange({ ...value, path: path ?? "" })} />
        </Field>
        <Field label="Top subcircuit" htmlFor="sim-top" help="The subcircuit to simulate. Empty: the only one in the file.">
          <input id="sim-top" value={value.top} onChange={(e) => onChange({ ...value, top: e.target.value })} />
        </Field>
      </>}

      {lay && <>
        <Field label="Layout" htmlFor="sim-layout" help="Any layout the earlier stages produced, or the design's current one.">
          <select id="sim-layout" aria-label="layout to simulate" value={lay.job ?? ""}
            onChange={(e) => onChange({ ...lay, job: e.target.value === "" ? null : e.target.value, backend: "" })}>
            {picks.filter((p) => p.stage === "").map((p) => <option key="cur" value="" disabled={!p.ok}>{p.label}{p.ok ? "" : ` (${p.reason})`}</option>)}
            {(["cell", "placing", "routing"] as const).map((stage) => {
              const list = picks.filter((p) => p.stage === stage);
              return list.length === 0 ? null : (
                <optgroup key={stage} label={{ cell: "Cell creation", placing: "Placing", routing: "Routing" }[stage]}>
                  {list.map((p) => <option key={p.job} value={p.job ?? ""} disabled={!p.ok}>{p.label}{p.ok ? "" : ` (${p.reason})`}</option>)}
                </optgroup>
              );
            })}
          </select>
        </Field>
        <Field label="Extraction" help="Devices only: the netlist of the drawn devices. With parasitics: also the extracted wiring resistance and capacitance.">
          <div className={css["choices"]} role="radiogroup" aria-label="extraction">
            {(["devices", "parasitics"] as ExtractMode[]).map((mode) => {
              const c = choiceOf(sources, mode);
              const ok = c?.ok ?? false;
              const label = mode === "devices" ? "Devices only" : "With parasitics";
              return (
                <label key={mode} className={css["choice"]} title={c?.reason}>
                  <input type="radio" name="sim-extract" value={mode} checked={lay.mode === mode} disabled={!ok}
                    onChange={() => onChange({ ...lay, mode, backend: "" })} /> {label}
                  {!ok && c && <span className={css["why"]}> ({c.reason})</span>}
                </label>
              );
            })}
          </div>
          {err && <div className={css["hint"]} role="alert">{err}</div>}
          {!err && !sources && <div className={css["hint"]}>Checking what can be extracted from this layout...</div>}
        </Field>
        {(() => {
          const usable = usableBackends(choiceOf(sources, lay.mode));
          return usable.length > 1 ? (
            <Field label="Extract with" htmlFor="sim-extract-backend" help="The backend that extracts the netlist. Empty: the first one that can.">
              <select id="sim-extract-backend" value={lay.backend} onChange={(e) => onChange({ ...lay, backend: e.target.value })}>
                <option value="">first available</option>
                {usable.map((b) => <option key={b.backend} value={b.backend}>{backendTitle(b.backend)}{b.via === "session" ? " (its own canvas)" : ""}</option>)}
              </select>
            </Field>
          ) : null;
        })()}
      </>}
    </div>
  );
}
