import { useEffect, useRef, useState } from "react";
import { TERMINAL_STATES } from "../api/types";
import { api } from "../store/settings";
import { fetchTemplates } from "../api/templates";
import { useJobRevs } from "./designContext";
import { flowChildren } from "./useJob";
import type { ArtifactFile, Job, NetlistOrigin, NetlistTemplateDetail } from "../api/types";

/**
 * The `sim.run` job of a shown job: the job itself, or the simulation step of a layout run (parent job `stage.run`). The parent
 * names it in a `child` event as soon as it starts (after the extraction), so a run still going shows its progress; the parent's
 * result names it once it ends.
 */
export function simChildId(job: Job | null | undefined): string | null {
  if (!job || job.op === "sim.run") return null;
  const rows = (job.result as { stages?: { stage?: string; job?: string }[] } | null)?.stages ?? [];
  const done = rows.find((r) => r.stage === "simulation" && r.job)?.job;
  if (done) return done;
  const started = flowChildren(job).filter((c) => c.stage === "simulation" && c.role === "stage");
  return started.length ? started[started.length - 1]!.job : null;
}

/** The job whose results the Simulation page shows, with its artifacts (the parent's child when a layout was simulated). */
export function useSimRun(job: Job | null | undefined, artifacts: ArtifactFile[]): { job: Job | null; artifacts: ArtifactFile[] } {
  const childId = simChildId(job);
  const [child, setChild] = useState<{ job: Job; artifacts: ArtifactFile[] } | null>(null);
  const childRef = useRef(child);
  childRef.current = child;
  const { doneRev } = useJobRevs();
  // another child: nothing to show until it is read; the same child read again (a job ended; doneRev bumps again for the late waveform files)
  // swaps the new copy in without blanking the results
  useEffect(() => { setChild(null); }, [childId]);
  useEffect(() => {
    if (!childId) return;
    let alive = true;
    const read = () => Promise.all([api.job(childId), api.artifacts(childId).catch(() => [] as ArtifactFile[])]).then(
      ([j, a]) => { if (alive) setChild((cur) => (cur && cur.job.id === childId && JSON.stringify(cur) === JSON.stringify({ job: j, artifacts: a }) ? cur : { job: j, artifacts: a })); },
      () => undefined,
    );
    void read();
    // while the simulation runs its progress and state are read every second (the parent's events do not carry them)
    const timer = setInterval(() => { if (!childRef.current || !TERMINAL_STATES.includes(childRef.current.job.state)) void read(); }, 1000);
    return () => { alive = false; clearInterval(timer); };
  }, [childId, doneRev]);
  if (job?.op === "sim.run") return { job, artifacts };
  return child && child.job.id === childId ? child : { job: null, artifacts: [] };
}

/** A netlist template's metadata with the testbench `vdd` of its PDK (`vdd` of the rendered detail), unless the template sets one. */
export function withPdkSupply(t: NetlistTemplateDetail): NetlistTemplateDetail {
  if (t.vdd == null || "vdd" in (t.testbench_params ?? {})) return t;
  return { ...t, testbench_params: { ...t.testbench_params, vdd: String(t.vdd) } };
}

/**
 * Metadata of the template that made the design's netlist: the netlist template it was started from (`design.netlist_template`,
 * GET /netlist-templates) or the backend generator template of its origin. The metadata may carry `testbench`, `testbench_roles`,
 * `testbench_bias` and `testbench_params`: the Simulation page preselects that testbench. Never required, a failure means no suggestion.
 */
export function useSuggestedTestbench(origin: NetlistOrigin | null | undefined, netlistTemplate?: string | null, pdk?: string | null): unknown {
  const backend = origin?.backend ?? "";
  const name = origin?.template ?? "";
  const own = netlistTemplate ?? "";
  const [meta, setMeta] = useState<unknown>(null);
  useEffect(() => {
    setMeta(null);
    let alive = true;
    if (own) {
      // the detail for the design's PDK carries the PDK's nominal supply, the default of the testbench's `vdd`
      api.netlistTemplate(own, pdk ?? undefined).then(
        (t) => { if (alive) setMeta(withPdkSupply(t)); },
        () => undefined,
      );
    } else if (backend && name) {
      fetchTemplates(backend).then(
        (r) => { if (alive) setMeta(r.templates.find((t) => t.name === name || t.aliases?.includes(name)) ?? null); },
        () => undefined,
      );
    }
    return () => { alive = false; };
  }, [backend, name, own, pdk]);
  return meta;
}
