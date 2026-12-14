import type { PdkInfo } from "../api/types";
import { pdkDefaultLabel } from "../lib/pdk";
import { Field } from "./ui";

type Props = {
  /** "" = the default (the netlist's process, else the design's). */
  value: string;
  onChange: (pdk: string) => void;
  pdks: PdkInfo[];
  /** PDK the netlist's device models identify. */
  detected?: string | null;
  designPdk?: string | null;
};

/** Process (PDK) of a cell-creation job. */
export function PdkPicker({ value, onChange, pdks, detected, designPdk }: Props) {
  const names = pdks.map((p) => p.name);
  // a stored choice that is no longer installed stays selectable instead of silently resetting
  const extra = value && !names.includes(value) ? [value] : [];
  return (
    <Field label="Process (PDK)" htmlFor="pdk-pick" help="The process the cell is built for; the backend list follows it.">
      <select id="pdk-pick" value={value} aria-label="process" onChange={(e) => onChange(e.target.value)}>
        <option value="">{pdkDefaultLabel(detected, designPdk)}</option>
        {[...names, ...extra].map((n) => {
          const info = pdks.find((p) => p.name === n);
          return <option key={n} value={n}>{n}{info && !info.installed ? " (not installed)" : ""}</option>;
        })}
      </select>
    </Field>
  );
}
