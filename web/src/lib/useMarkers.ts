import { useEffect, useState } from "react";
import { api } from "../store/settings";
import type { MarkerSet } from "./layoutView";
import { useJobRevs } from "./designContext";

const RETRY_MS = 1000;
const RETRY_MAX = 3;

export type MarkerState = { markers: MarkerSet | null; note: string | null };

/**
 * The DRC markers of a finished DRC job. Keyed by the job only (a design update while the job is shown must not
 * drop and refetch them); a failed read is tried again a few times, since the report is read right when the job ends.
 */
export function useMarkers(design: string | null, job: string | null): MarkerState {
  const [state, setState] = useState<MarkerState & { key: string }>({ markers: null, note: null, key: "" });
  const { doneRev } = useJobRevs();
  const key = design && job ? `${design}|${job}` : "";
  useEffect(() => {
    if (!design || !job) return;
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const load = (attempt: number) => {
      Promise.resolve()
        .then(() => api.layoutMarkers(design, job))
        .then((m) => { if (alive) setState({ markers: m ?? null, note: null, key }); })
        .catch((e) => {
          if (!alive) return;
          if (attempt < RETRY_MAX) timer = setTimeout(() => load(attempt + 1), RETRY_MS);
          else setState({ markers: null, note: e instanceof Error ? e.message : String(e), key });
        });
    };
    load(0);
    return () => { alive = false; clearTimeout(timer); };
  }, [design, job, key, doneRev]); // a job ending (the report may land late) reads them again; the shown ones stay until then
  // another job than the one loaded: nothing to show yet
  return state.key === key && key !== "" ? { markers: state.markers, note: state.note } : { markers: null, note: null };
}
