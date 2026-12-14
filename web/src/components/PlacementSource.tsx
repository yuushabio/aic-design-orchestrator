import { useRenders } from "./RenderPanel";
import { allRenders, renderLabel, sourceBackends } from "../lib/renderSource";
import { Field } from "./ui";
import css from "./PluginPicker.module.css";

type Props = {
  design: string;
  /** Changes when the design changes (a new placing job finished), so the list reloads. */
  version: string | undefined;
  /** "" (the design's own layout), "current" or a job id. */
  value: string;
  onChange: (v: string) => void;
};

/** Routing: route the design's own layout, or a placement another backend made (`placement_from`). */
export function PlacementSourceSelect({ design, version, value, onChange }: Props) {
  const { data } = useRenders(design, "placing", version);
  const renders = allRenders(sourceBackends(undefined, data));
  return (
    <div className={css["picker"]} data-testid="placement-source">
      <Field label="Placement source" htmlFor="placement-from"
        help={value ? "The router builds its own devices for the netlist and applies this placement to them; device sizes differ between generators, so overlaps are reported (and removed by legalising)." : "Which placement the router starts from."}>
        <select id="placement-from" value={value} aria-label="placement source" onChange={(e) => onChange(e.target.value)}>
          <option value="">the design's layout (own placement)</option>
          <option value="current">current placement (last placing job)</option>
          {renders.map((r) => (
            <option key={r.job} value={r.job} disabled={!r.placement}
              title={r.placement ? undefined : "this job exported no placement"}>
              {r.job} · {r.backend} · {renderLabel(r)}{r.placement ? "" : " - no placement"}
            </option>
          ))}
        </select>
      </Field>
    </div>
  );
}
