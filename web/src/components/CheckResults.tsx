import { AlertTriangle, CheckCircle2, Loader2, XCircle } from "lucide-react";
import type { Job } from "../api/types";
import { timeAgo } from "../lib/jobs";
import { checkVerdict, latestPerBackend, type Verdict, type VerdictTone } from "../lib/verdict";
import { Section, StateChip, TableWrap, ui } from "./ui";
import css from "./CheckResults.module.css";

/*
 * The verdict of a check stage (Verification), at the top of the left pane so it is seen without scrolling:
 *   - one banner with the verdict of the shown run ("DRC clean: 0 violations (…)", "Failed: <reason>", ...)
 *   - the latest run of this check on each backend, so a run on one backend never hides the result of another
 */

const ICON: Record<VerdictTone, typeof CheckCircle2> = { ok: CheckCircle2, err: XCircle, warn: AlertTriangle, info: Loader2 };

/** One line with icon and colour for a verdict. */
export function VerdictLine({ verdict, big }: { verdict: Verdict; big?: boolean }) {
  const Icon = ICON[verdict.tone];
  return (
    <span className={`${css["line"]} ${css[verdict.tone]} ${big ? css["big"] : ""}`} data-kind={verdict.kind}>
      <Icon size={big ? 20 : 14} className={verdict.kind === "running" ? css["spin"] : undefined} aria-hidden />
      <span>{verdict.text}</span>
    </span>
  );
}

export function CheckResults({ label, action, history, job, selected, onSelect }: {
  /** Action label ("DRC", "LVS"). */
  label: string;
  action: string;
  /** Jobs of the stage (any action), newest first. */
  history: Job[];
  /** The run the Results card shows (the live copy when it is still running), or null. */
  job: Job | null;
  selected: string | null;
  onSelect: (id: string) => void;
}) {
  const perBackend = latestPerBackend(history, action).map((j) => (job && j.id === job.id ? job : j));
  const verdict = job ? checkVerdict(job) : null;
  return (
    <Section title={`${label} verdict`} testId="verdict"
      aside={job ? <a href={`#/jobs/${job.id}`} className={ui["mono"]} title="Open the job page">job {job.id}</a> : undefined}>
      <div className={`${css["banner"]} ${verdict ? css[`${verdict.tone}Bg`] : css["none"]}`} role="status" data-testid="verdict-banner">
        {verdict ? <VerdictLine verdict={verdict} big /> : <span className={ui["muted"]}>No {label} run yet.</span>}
        {job && verdict && <span className={css["who"]}>{job.backend} · {timeAgo(job.finished_at ?? job.started_at ?? job.created_at)}</span>}
      </div>
      {perBackend.length > 1 && (
        <TableWrap>
          <table aria-label={`${label} results per backend`} className={css["table"]}>
            <thead><tr><th>Backend</th><th>Verdict</th><th className={ui["hideSm"]}>When</th><th>Job</th></tr></thead>
            <tbody>
              {perBackend.map((j) => (
                <tr key={j.id} className={`${ui["clickRow"]} ${selected === j.id ? ui["selRow"] : ""}`} aria-selected={selected === j.id || undefined}
                  onClick={() => onSelect(j.id)} title="Show this run">
                  <td><b>{j.backend}</b></td>
                  <td><VerdictLine verdict={checkVerdict(j)} /></td>
                  <td className={`${ui["hideSm"]} ${ui["muted"]}`} title={new Date(j.created_at).toLocaleString()}>{timeAgo(j.finished_at ?? j.started_at ?? j.created_at)}</td>
                  <td className={ui["mono"]}><a href={`#/jobs/${j.id}`} onClick={(e) => e.stopPropagation()}>{j.id}</a> <StateChip state={j.state} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableWrap>
      )}
    </Section>
  );
}
