import { useEffect, useRef, useState } from "react";
import { api } from "../store/settings";
import { logUi } from "../store/console";
import type { ArtifactFile, Job, JobState } from "../api/types";
import { useJobStream } from "./useJobStream";
import { useJob } from "./useJob";
import { useJobRevs } from "./designContext";
import { useFinalRefresh } from "./useFinalRefresh";
import type { JobStream } from "./jobEvents";

/** Everything the results, console and data panels show about one job; one subscription shared by all of them. */
export type JobData = {
  jobId: string | null;
  job: Job | null;
  error: unknown;
  stream: JobStream;
  artifacts: ArtifactFile[];
  state: JobState;
  live: boolean;
};

/** Poll a job, stream its events and load its artifacts once it is finished. `onDone` fires when it ends. */
export function useJobData(jobId: string | null, onDone?: () => void): JobData {
  const cb = useRef(onDone);
  cb.current = onDone;
  const seenLive = useRef<string | null>(null);
  const { job, error } = useJob(jobId, (j) => {
    if (seenLive.current === j.id) logUi(j.state === "succeeded" ? "info" : "warn", `job ${j.id} ${j.state}${j.error ? `: ${j.error}` : ""}`);
    cb.current?.();
  });
  const { stream } = useJobStream(jobId);
  const [artifacts, setArtifacts] = useState<ArtifactFile[]>([]);
  const state: JobState = job?.state ?? stream.state ?? "queued";
  const live = state === "queued" || state === "running";
  if (jobId && job && live) seenLive.current = jobId;

  useEffect(() => { setArtifacts([]); }, [jobId]);
  // the job's last files (design log, lyrdb, report) land after the state flips: read again shortly after it
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, [jobId]);
  const readArtifacts = () => {
    if (!jobId) return;
    api.artifacts(jobId).then((a) => {
      if (!alive.current) return;
      setArtifacts((cur) => (JSON.stringify(cur) === JSON.stringify(a) ? cur : a));
    }, () => undefined);
  };
  useFinalRefresh(jobId, !live, readArtifacts);
  // the shared job events (any job of the design ended, here or elsewhere, plus the delayed reads for its late files)
  const { doneRev } = useJobRevs();
  const seenRev = useRef(doneRev);
  useEffect(() => {
    if (seenRev.current === doneRev) return;
    seenRev.current = doneRev;
    if (!live) readArtifacts();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [doneRev]);

  return { jobId, job, error, stream, artifacts, state, live };
}
