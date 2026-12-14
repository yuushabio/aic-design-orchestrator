import { useEffect, useState } from "react";
import { api } from "../store/settings";
import type { JobEvent } from "../api/types";
import { initialStream, reduceEvent, type JobStream } from "./jobEvents";

/** Subscribe to a job's event WebSocket, reconnecting from the last seen seq until terminal. */
export function useJobStream(jobId: string | null): { stream: JobStream; error: string | null } {
  const [stream, setStream] = useState<JobStream>(initialStream);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setStream(initialStream);
    setError(null);
    if (!jobId) return;
    let closed = false;
    let ws: WebSocket | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let last = -1;
    let done = false;

    const connect = () => {
      ws = new WebSocket(api.eventsUrl(jobId, last + 1));
      ws.onmessage = (m) => {
        const ev = JSON.parse(String(m.data)) as JobEvent;
        last = Math.max(last, ev.seq);
        setStream((s) => {
          const n = reduceEvent(s, ev);
          done = n.done;
          return n;
        });
      };
      ws.onclose = (c) => {
        if (closed || done) return;
        if (c.code === 4401) { setError("unauthorized: set the API token in Settings"); return; }
        if (c.code === 4404) { setError("unknown job"); return; }
        if (c.code === 1000) return;
        timer = setTimeout(connect, 1000);
      };
    };
    connect();
    return () => { closed = true; clearTimeout(timer); ws?.close(); };
  }, [jobId]);

  return { stream, error };
}
