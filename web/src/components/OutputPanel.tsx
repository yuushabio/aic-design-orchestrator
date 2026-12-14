import { useEffect, useState, type ReactNode } from "react";
import { Ban, Braces, Download, Eye, EyeOff, FileText, Image as ImageIcon, Layers, Terminal } from "lucide-react";
import { api, useSettings } from "../store/settings";
import type { ArtifactFile, Diagnostic, Job } from "../api/types";
import { flowChildren } from "../lib/useJob";
import { useJobData, type JobData } from "../lib/useJobData";
import { formatSize } from "../lib/format";
import { useReveal } from "./Workspace";
import { jobDuration, jobStage, timeAgo } from "../lib/jobs";
import { isTextArtifact } from "../lib/textArtifact";
import { resultVerdict } from "../lib/verdict";
import { LayoutViewer } from "./LayoutViewer";
import { SimResults } from "./SimResults";
import { TextView } from "./TextArtifact";
import { Bar, Empty, ErrorBox, Notice, Section, StateChip, SubHead, TableWrap, ui } from "./ui";
import css from "./OutputPanel.module.css";

/*
 * Results of one job, the same on every stage page and on the job page:
 *   status line -> verdict / summary + messages -> metrics (or sim measures/charts, diagnostics)
 *   -> outputs (view / download) -> links to the Console and Data panels (log, request, raw result live there).
 */

export const LAYOUT_FILE = /\.(gds|gds2|gdsii|oas|oasis)$/i;
const IMG = /\.(png|svg|jpe?g|gif)$/i;

type Props = {
  jobId: string;
  /** Job data shared with the console / data panels; without it the panel subscribes to the job itself. */
  data?: JobData;
  /** Stage summary stored on the design for this job (shown when the result has no verdict). */
  summary?: string;
  onDone?: () => void;
  title?: string;
};

export function OutputPanel(props: Props) {
  return props.data ? <OutputBody {...props} data={props.data} /> : <OwnData {...props} />;
}

function OwnData(props: Props) {
  const data = useJobData(props.jobId, props.onDone);
  return <OutputBody {...props} data={data} />;
}

function OutputBody({ jobId, data, summary, title = "Results" }: Props & { data: JobData }) {
  const { job, error, stream, artifacts, state, live } = data;
  const reveal = useReveal();
  const result = job?.result as Record<string, unknown> | null | undefined;
  const isFlow = job?.op === "flow.run";

  return (
    <Section title={title} testId="results"
      aside={<a href={`#/jobs/${jobId}`} className={ui["mono"]} title="Open the job page">job {jobId}</a>}>
      <div className={css["status"]}>
        <StateChip state={state} />
        {job && <span><span className={ui["mono"]}>{job.op}</span> on <b>{job.backend}</b></span>}
        {job && <JobTimes job={job} />}
        <span className={ui["grow"]} />
        {live && job && <button className="danger small" onClick={() => void api.cancel(jobId)}><Ban size={14} /> Cancel</button>}
      </div>
      <ErrorBox error={error} />
      {job?.error && <div className={ui["error"]}>{job.error}</div>}
      {live && <div className={css["progress"]}><Bar fraction={stream.fraction} /><span className={ui["muted"]}>{stream.message || "waiting..."}</span></div>}

      {isFlow && <FlowStages job={job ?? null} />}
      {!live && result && !isFlow && <ResultView op={job?.op ?? ""} result={result} jobId={jobId} artifacts={artifacts} summary={summary} />}

      {artifacts.length > 0 && <Outputs jobId={jobId} artifacts={artifacts} />}

      {reveal && (
        <div className={css["links"]}>
          <button className="small" onClick={() => reveal("console")}><Terminal size={13} /> Open in Console <span className={ui["muted"]}>({stream.logs.length} line{stream.logs.length === 1 ? "" : "s"})</span></button>
          {job && <button className="small" onClick={() => reveal("data")}><Braces size={13} /> Open in Data</button>}
        </div>
      )}
    </Section>
  );
}

/** Same thing under the name the job page uses. */
export const RunResults = OutputPanel;

function JobTimes({ job }: { job: Job }) {
  const st = jobStage(job);
  return (
    <span className={css["times"]}>
      {st && <span title="design / stage / action">{st.stage}{st.action ? `:${st.action}` : ""}</span>}
      <span title={job.created_at}>{timeAgo(job.started_at ?? job.created_at)}</span>
      {job.finished_at && <span title="run time">{jobDuration(job)}</span>}
    </span>
  );
}

type FlowRow = { stage: string; action?: string | null; backend?: string; job?: string; state: string; error?: string };

/** Stage table of a flow job: from the result when it is done, else from the child events. */
export function FlowStages({ job }: { job: Job | null }) {
  const rows: FlowRow[] = ((job?.result as { stages?: FlowRow[] } | null)?.stages)
    ?? flowChildren(job).filter((k) => k.role !== "export").map((k) => ({ stage: k.stage, action: k.action, job: k.job, state: "running" }));
  const messages = ((job?.result as { messages?: string[] } | null)?.messages) ?? [];
  if (rows.length === 0) return <Empty>No stages ran yet.</Empty>;
  return (
    <>
      <TableWrap>
        <table aria-label="flow stages">
          <thead><tr><th>Stage</th><th>Action</th><th>Backend</th><th>State</th><th>Job</th></tr></thead>
          <tbody>
            {rows.map((r, i) => (
              <tr key={`${r.stage}${i}`}>
                <td><b>{r.stage}</b></td>
                <td>{r.action ?? <span className={ui["muted"]}>default</span>}</td>
                <td>{r.backend || <span className={ui["muted"]}>-</span>}</td>
                <td><StateChip state={r.state === "done" ? "succeeded" : r.state} />{r.error && <div className={css["err"]}>{r.error}</div>}</td>
                <td className={ui["mono"]}>{r.job ? <a href={`#/jobs/${r.job}`}>{r.job}</a> : <span className={ui["muted"]}>-</span>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </TableWrap>
      {messages.length > 0 && <ul className={css["msgs"]}>{messages.map((m, i) => <li key={i}>{m}</li>)}</ul>}
    </>
  );
}

/** Verdict of a result as a tone + text, or null when the op has none (lib/verdict.ts; a failed result names its reason). */
export const verdict = resultVerdict;

function ResultView({ op, result, jobId, artifacts, summary }: { op: string; result: Record<string, unknown>; jobId: string; artifacts: ArtifactFile[]; summary?: string }) {
  const messages = ((result["messages"] as string[] | undefined) ?? []).map(String);
  const v = verdict(op, result);
  const lead = v?.text ?? summary ?? null;
  // messages already said by the lead line (a stage summary joins them, a failure names the first message) are not repeated
  const rest = messages.filter((m) => !(lead ?? "").includes(m) && m !== summary);
  const diags = op === "netlist.check" ? (result["diagnostics"] as Diagnostic[] | undefined) ?? [] : [];
  const metrics = (result["metrics"] && typeof result["metrics"] === "object" ? result["metrics"] : {}) as Record<string, unknown>;
  const tone = v ? v.tone : result["ok"] !== false ? "ok" : "err";
  return (
    <div className={css["result"]}>
      {lead && <Notice tone={tone} role="status"><b>{lead}</b></Notice>}
      {rest.length > 0 && op !== "netlist.check" && <ul className={css["msgs"]} aria-label="messages">{rest.map((m, i) => <li key={i}>{m}</li>)}</ul>}
      {diags.length > 0 && (
        <ul className={css["diags"]}>
          {diags.map((d, i) => <li key={i} className={d.severity === "error" ? css["dErr"] : css["dWarn"]}>line {d.line}: {d.message}</li>)}
        </ul>
      )}
      {Object.keys(metrics).length > 0 && <MetricsTable metrics={metrics} />}
      {op === "sim.run" && <SimResults result={result} jobId={jobId} artifacts={artifacts} />}
      {!lead && messages.length === 0 && Object.keys(metrics).length === 0 && op !== "sim.run" && <Empty>The result carries no messages or metrics; see the raw result in the Data panel.</Empty>}
    </div>
  );
}

function fmt(v: unknown): string {
  if (typeof v === "number") return Number.isInteger(v) ? String(v) : String(Math.round(v * 1e4) / 1e4);
  return typeof v === "object" ? JSON.stringify(v) : String(v);
}

/** The `metrics` of a result as a two-column name / value table (wraps into columns on wide screens). */
export function MetricsTable({ metrics }: { metrics: Record<string, unknown> }) {
  return (
    <div className={css["metricsWrap"]}>
      <SubHead>Metrics</SubHead>
      <table className={css["metrics"]} aria-label="metrics">
        <thead><tr><th>Metric</th><th className={ui["num"]}>Value</th></tr></thead>
        <tbody>
          {Object.entries(metrics).map(([k, v]) => <tr key={k}><td>{k}</td><td className={`${ui["num"]} ${ui["mono"]}`}>{fmt(v)}</td></tr>)}
        </tbody>
      </table>
    </div>
  );
}

export { formatSize };

/** A download link that also works with an API token (fetches the blob then). */
export function DownloadLink({ jobId, name, children }: { jobId: string; name: string; children?: ReactNode }) {
  const token = useSettings((s) => s.token);
  const download = async (e: React.MouseEvent) => {
    if (!token) return; // the plain link works without auth
    e.preventDefault();
    const b = await api.artifactBlob(jobId, name);
    const u = URL.createObjectURL(b);
    const a = document.createElement("a");
    a.href = u; a.download = name.split("/").pop() ?? name; a.click();
    URL.revokeObjectURL(u);
  };
  return (
    <a href={api.artifactUrl(jobId, name)} download onClick={(e) => void download(e)} aria-label={`download ${name}`} className={css["dl"]}>
      <Download size={14} />{children ?? <span className={css["dlText"]}>Download</span>}
    </a>
  );
}

type Kind = "layout" | "text" | "image" | "file";
const kindOf = (n: string): Kind => (LAYOUT_FILE.test(n) ? "layout" : IMG.test(n) ? "image" : isTextArtifact(n) ? "text" : "file");

/** Output files of a job: one row each (name, size, view, download); a view opens under its row. */
export function Outputs({ jobId, artifacts }: { jobId: string; artifacts: ArtifactFile[] }) {
  const [open, setOpen] = useState<string | null>(null);
  return (
    <div className={css["outputs"]}>
      <SubHead>Outputs <span className={ui["muted"]}>({artifacts.length})</span></SubHead>
      <ul className={css["files"]} aria-label="outputs">
        {artifacts.map((a) => {
          const k = kindOf(a.name);
          const on = open === a.name;
          const toggle = () => setOpen(on ? null : a.name);
          return (
            <li key={a.name} className={`${css["file"]} ${on ? css["fileOn"] : ""}`}>
              <div className={css["fileRow"]}>
                <span className={css["fileIcon"]} aria-hidden>{k === "layout" ? <Layers size={14} /> : k === "image" ? <ImageIcon size={14} /> : <FileText size={14} />}</span>
                <span className={css["fileName"]} title={a.name}>{a.name}</span>
                <span className={css["fileSize"]}>{formatSize(a.size)}</span>
                <span className={css["fileActions"]}>
                  {k === "layout" && <button className="small" onClick={toggle} aria-pressed={on}><Layers size={14} /> {on ? "Hide layout" : "View layout"}</button>}
                  {(k === "text" || k === "image") && (
                    <button className="small" onClick={toggle} aria-pressed={on} aria-label={`${on ? "Hide" : "Show"} ${a.name}`}>
                      {on ? <EyeOff size={14} /> : <Eye size={14} />} {on ? "Hide" : "Show"}
                    </button>
                  )}
                  <DownloadLink jobId={jobId} name={a.name} />
                </span>
              </div>
              {on && (
                <div className={css["fileView"]} aria-label={k === "layout" ? "layout view" : undefined}>
                  {k === "layout" && <LayoutViewer key={a.name} source={{ kind: "artifact", job: jobId, name: a.name }} />}
                  {k === "text" && <TextView jobId={jobId} file={a} />}
                  {k === "image" && <ImagePreview jobId={jobId} name={a.name} />}
                </div>
              )}
            </li>
          );
        })}
      </ul>
    </div>
  );
}

function ImagePreview({ jobId, name }: { jobId: string; name: string }) {
  const [src, setSrc] = useState<string | null>(null);
  useEffect(() => {
    let alive = true;
    let objUrl: string | null = null;
    api.artifactBlob(jobId, name).then((b) => {
      if (!alive) return;
      objUrl = URL.createObjectURL(b);
      setSrc(objUrl);
    }, () => undefined);
    return () => { alive = false; if (objUrl) URL.revokeObjectURL(objUrl); };
  }, [jobId, name]);
  return src ? <img className={css["img"]} src={src} alt={name} /> : <span className={ui["muted"]}>Loading...</span>;
}
