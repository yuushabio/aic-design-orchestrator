import { useEffect, useState } from "react";
import { api } from "../store/settings";
import type { Job } from "../api/types";
import { designHref } from "../lib/route";
import { jobDuration, jobStage } from "../lib/jobs";
import { useJobData } from "../lib/useJobData";
import { ConsolePanel } from "../components/ConsolePanel";
import { DataPanel } from "../components/DataPanel";
import { LayoutViewer } from "../components/LayoutViewer";
import { LAYOUT_FILE, OutputPanel } from "../components/OutputPanel";
import { Workspace, type PanelDef } from "../components/Workspace";
import { Disclosure, Empty, ErrorBox, PageHeader, PropList, Section, StateChip, ui } from "../components/ui";

export { formatSize, LAYOUT_FILE } from "../components/OutputPanel";

/**
 * One job as a workspace: the run info and the same Results block as the stage pages on the left,
 * the layout the job produced on the right, console and data in the dock below.
 */
export function JobDetailPage({ id }: { id: string }) {
  const [job, setJob] = useState<Job | null>(null);
  const [err, setErr] = useState<unknown>(null);
  const [version, setVersion] = useState(0);
  const data = useJobData(id, () => setVersion((v) => v + 1));
  const [layoutFile, setLayoutFile] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    api.job(id).then((j) => alive && setJob(j), (e) => alive && setErr(e));
    return () => { alive = false; };
  }, [id, version]);

  const layouts = data.artifacts.filter((a) => LAYOUT_FILE.test(a.name));
  const shownLayout = layouts.find((a) => a.name === layoutFile)?.name ?? layouts[0]?.name ?? null;
  const st = jobStage(job);
  const params = job ? Object.entries(job.request).filter(([k, v]) => k !== "_stage" && v !== null && v !== undefined && !(typeof v === "object" && Object.keys(v as object).length === 0)) : [];

  const controls = (
    <>
      <PageHeader title={<>Job <span className={ui["mono"]}>{id}</span></>}
        status={job && <StateChip state={job.state} />}
        meta={job && <><span className={ui["mono"]}>{job.op}</span><span>on <b>{job.backend}</b></span>
          {st && <a href={designHref(st.design, st.stage, st.action ?? undefined)}>{st.design} / {st.stage}{st.action ? `:${st.action}` : ""}</a>}</>} />
      <ErrorBox error={err} />
      {job && (
        <Section title="Run">
          <PropList rows={[
            { label: "Operation", value: <span className={ui["mono"]}>{job.op}</span> },
            { label: "Backend", value: job.backend },
            st && { label: "Design / stage", value: <a href={designHref(st.design, st.stage, st.action ?? undefined)}>{st.design} / {st.stage}{st.action ? ` (${st.action})` : ""}</a> },
            { label: "Created", value: new Date(job.created_at).toLocaleString() },
            { label: "Run time", value: jobDuration(job) },
            { label: "Run directory", value: <span className={ui["mono"]}>{job.run_dir}</span> },
          ]} />
          {params.length > 0 && (
            <Disclosure summary="Parameters " count={`(${params.length})`}>
              <PropList rows={params.map(([k, v]) => ({ label: <span className={ui["mono"]}>{k}</span>, key: k, value: <span className={ui["mono"]}>{typeof v === "string" ? v : JSON.stringify(v)}</span> }))} />
            </Disclosure>
          )}
        </Section>
      )}
      <OutputPanel jobId={id} data={data} title="Results" />
    </>
  );

  const panels: PanelDef[] = [
    {
      id: "layout", available: layouts.length > 0,
      node: shownLayout ? (
        <div data-testid="job-layout">
          {layouts.length > 1 && (
            <select aria-label="layout file" value={shownLayout} onChange={(e) => setLayoutFile(e.target.value)}>
              {layouts.map((a) => <option key={a.name} value={a.name}>{a.name}</option>)}
            </select>
          )}
          <LayoutViewer key={shownLayout} source={{ kind: "artifact", job: id, name: shownLayout }} />
        </div>
      ) : <Empty>This job produced no layout file.</Empty>,
    },
    { id: "console", available: true, node: <ConsolePanel data={data} /> },
    { id: "data", available: true, node: <DataPanel data={data} netlist={null} /> },
  ];

  return <Workspace stage="job" controls={controls} panels={panels} />;
}
