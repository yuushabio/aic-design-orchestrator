import { useState } from "react";
import type { TbKind } from "../api/sim";
import { baseValues, groupKinds, isActive, oneLine } from "../lib/testbench";
import css from "./SimSetup.module.css";

/** The metrics a class reports in its default configuration. */
export function reported(kind: TbKind): string[] {
  const values = baseValues(kind);
  return kind.metrics.filter((m) => isActive(m.when, values)).map((m) => m.label);
}

/**
 * The testbench classes, grouped by circuit type: each a card with its name, a one-line description and the metrics it
 * reports. "Custom" leaves the testbench to the generated rows (sources, analyses, measures) the user writes.
 * With `collapsible`, picking a class folds the list to the picked card (and a "Change class" button), so the port table
 * and parameters come up the page.
 */
export function TbClassPicker({ kinds, value, onChange, disabled, collapsible }: {
  kinds: TbKind[];
  /** Id of the picked class; "" = custom. */
  value: string;
  onChange: (id: string) => void;
  disabled?: boolean;
  collapsible?: boolean;
}) {
  const [choosing, setChoosing] = useState(false);
  const folded = Boolean(collapsible) && value !== "" && !choosing && kinds.some((k) => k.id === value);
  const groups = groupKinds(kinds);
  const pick = (id: string) => { setChoosing(false); onChange(id); };
  const card = (id: string, group: string, name: string, text: string, metrics: string) => (
    <button key={id || "custom"} type="button" role="radio" aria-checked={value === id} className={css["class"]} disabled={disabled}
      aria-label={`testbench class ${name}`} data-class={id || "custom"} onClick={() => pick(id)}>
      <span className={css["classGroup"]}>{group}</span>
      <span className={css["className"]}>{name}</span>
      <span className={css["classText"]}>{text}</span>
      {metrics && <span className={css["classMetrics"]}>Reports: {metrics}</span>}
    </button>
  );
  if (folded) {
    const k = kinds.find((x) => x.id === value) as TbKind;
    return (
      <div role="radiogroup" aria-label="testbench class" data-testid="tb-classes">
        <div className={css["classes"]}>
          {card(k.id, k.group, k.label, oneLine(k.summary), reported(k).join(", "))}
          <div><button type="button" className="small" onClick={() => setChoosing(true)}>Change class</button></div>
        </div>
      </div>
    );
  }
  return (
    <div role="radiogroup" aria-label="testbench class" data-testid="tb-classes">
      <div className={css["classes"]}>
        {groups.flatMap((g) => g.kinds).map((k) => card(k.id, k.group, k.label, oneLine(k.summary), reported(k).join(", ")))}
        {card("", "Custom", "Custom", "Write the sources, analyses and measures yourself under Show generated testbench.", "")}
      </div>
      {collapsible && value !== "" && <div style={{ marginTop: "var(--sp-1)" }}><button type="button" className="small" onClick={() => setChoosing(false)}>Keep {kinds.find((k) => k.id === value)?.label ?? "this class"}</button></div>}
    </div>
  );
}
