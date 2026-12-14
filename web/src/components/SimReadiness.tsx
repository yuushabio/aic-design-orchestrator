import type { SimCheck, SimReadiness as Readiness } from "../api/sim";
import css from "./SimSetup.module.css";

/** One check of the readiness line: a mark, its name and what was found (or why it is missing) as a tooltip. */
function Check({ check, na }: { check: SimCheck; na?: boolean }) {
  const cls = na ? css["na"] : check.ok ? css["yes"] : css["no"];
  const mark = na ? "-" : check.ok ? "✓" : "✗";
  return (
    <span title={check.detail || undefined} data-ok={na ? "na" : String(check.ok)}>
      <span className={cls} aria-hidden>{mark}</span>{check.label}
      <span className={css["hint"]}>{check.detail ? ` (${check.detail})` : ""}</span>
    </span>
  );
}

/** What a simulation needs, in one line: a simulator backend, the PDK's device models and (for a layout) an extraction backend. */
export function SimReadiness({ readiness, error, layout }: { readiness: Readiness | null; error?: string; layout: boolean }) {
  if (error) return <div className={css["problem"]} role="alert">Could not check what is ready: {error}</div>;
  if (!readiness) return <div className={css["hint"]}>Checking the simulator and models...</div>;
  return (
    <div className={css["ready"]} data-testid="sim-readiness" role="status" aria-label="readiness">
      <Check check={readiness.simulator} />
      <Check check={readiness.models} />
      <Check check={readiness.extraction} na={!layout} />
    </div>
  );
}
