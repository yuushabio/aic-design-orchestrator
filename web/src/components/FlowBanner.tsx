import { X } from "lucide-react";
import { useDesignCtx } from "../lib/designContext";
import { flowChildren, useJob } from "../lib/useJob";
import { StateChip } from "./ui";
import css from "./FlowBanner.module.css";

/** Strip above the page while a flow started from this UI runs (or until dismissed). */
export function FlowBanner() {
  const ctx = useDesignCtx();
  const { job } = useJob(ctx.flowJob, () => ctx.refresh());
  if (!ctx.flowJob || !job) return null;
  const kids = flowChildren(job);
  const stages = (job.result as { stages?: { stage: string; state: string; job?: string }[] } | null)?.stages;
  return (
    <div className={css["banner"]} role="status">
      <b>Flow</b>
      <StateChip state={job.state} />
      <span className={css["steps"]}>
        {(stages ?? kids.filter((k) => k.role !== "export").map((k) => ({ stage: k.stage, state: "running", job: k.job }))).map((s, i) => (
          <a key={`${s.stage}${i}`} href={s.job ? `#/jobs/${s.job}` : undefined} className={css["step"]}>{s.stage}{stages ? `: ${s.state}` : ""}</a>
        ))}
      </span>
      {job.error && <span className={css["err"]}>{job.error}</span>}
      <a href={`#/jobs/${job.id}`}>details</a>
      <button className="ghost small icon" aria-label="Dismiss" onClick={() => ctx.setFlowJob(null)}><X size={14} /></button>
    </div>
  );
}
