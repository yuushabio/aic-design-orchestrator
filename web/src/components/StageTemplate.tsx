import type { ReactNode } from "react";
import type { Design, LibrarySummary } from "../api/types";
import { designHref } from "../lib/route";
import { netlistLabel, netlistTitle } from "../lib/netlist";
import { describeLayout } from "../lib/stages";
import { Notice, PropList, Section, ui } from "./ui";
import css from "./StageTemplate.module.css";

/**
 * The one stage-page template. Every stage renders the same slots in the same order; a slot left empty
 * is not rendered. Stage-specific content plugs into a slot instead of adding its own card:
 *
 *   header         stage number + name, status, last run, action tabs
 *   verdict        the outcome of a check stage (Verification: DRC / LVS verdict of the shown run, latest run per backend)
 *   inputs         what the stage consumes (StageInputs: netlist, layout, device library, process, top)
 *   data           design data edited here (netlist editor, file upload, abstract blocks)
 *   configuration  backend, then stage pickers, algorithm / plugin, then op parameters (+ one Advanced)
 *   run            the run bar: Run stage, Run from here, Run flow
 *   results        the shared Results block (status, verdict, metrics, viewer, outputs, log)
 *   history        earlier runs of this stage
 */
export const STAGE_SLOTS = ["header", "verdict", "inputs", "data", "configuration", "run", "results", "history"] as const;
export type StageSlot = (typeof STAGE_SLOTS)[number];
export type StageSlots = Partial<Record<StageSlot, ReactNode>>;

export function StageTemplate(slots: StageSlots) {
  return (
    <div className={css["page"]} data-testid="stage-template">
      {STAGE_SLOTS.map((name) => (slots[name] ? <div key={name} data-slot={name} className={css["slot"]}>{slots[name]}</div> : null))}
    </div>
  );
}

/** Inputs of a stage, the same rows on every stage; missing inputs become warnings with a fix link. */
export function StageInputs({ design, name, library, missing, tops, onTop }: {
  design: Design | null; name: string; library?: LibrarySummary | null; missing: string[];
  /** The netlist's cells that can be the top; with `onTop` the top cell row is a select. */
  tops?: string[]; onTop?: (top: string) => void | Promise<void>;
}) {
  const d = design;
  const choices = tops && d?.top && !tops.includes(d.top) ? [d.top, ...tops] : tops ?? [];
  return (
    <Section title="Inputs" aside={<a href={designHref(name, "netlist", "edit")}>edit netlist</a>}>
      <PropList label="stage inputs" rows={[
        { label: "Netlist", value: d?.netlist ? <span className={ui["mono"]} title={netlistTitle(d)}>{netlistLabel(d)}</span> : <span className={ui["muted"]}>none yet</span> },
        { label: "Layout", value: d?.layout ? describeLayout(d.layout) : <span className={ui["muted"]}>none yet</span> },
        library && {
          label: "Device library", testId: "device-library",
          value: <>{library.device_cells} device cell{library.device_cells === 1 ? "" : "s"}, {library.instances} instance{library.instances === 1 ? "" : "s"}, made by {library.producer}
            {" "}<span className={ui["muted"]}>({library.devices.map((x) => `${x.count}x ${x.cell}`).join(", ")})</span></>,
        },
        { label: "Process", value: d?.pdk ?? <span className={ui["muted"]}>-</span> },
        { label: "Top cell", testId: "top-cell", value: onTop && choices.length > 0
          ? (
            <select aria-label="top cell" className={ui["mono"]} value={d?.top ?? ""} onChange={(e) => void onTop(e.target.value)}
              title="The cell of the netlist the stages after the netlist work on">
              {!d?.top && <option value="">(detect from the netlist)</option>}
              {choices.map((t) => <option key={t} value={t}>{t}</option>)}
            </select>
          )
          : d?.top ? <span className={ui["mono"]}>{d.top}</span> : <span className={ui["muted"]}>-</span> },
      ]} />
      {missing.map((m) => (
        <Notice key={m} tone="warn" role="alert">Missing input: {m}.{" "}
          {m === "netlist" ? <a href={designHref(name, "netlist", "edit")}>Add a netlist</a> : <a href={designHref(name, "cell")}>Create the cell first</a>}</Notice>
      ))}
    </Section>
  );
}
