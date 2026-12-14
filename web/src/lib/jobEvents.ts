import type { Job, JobEvent, JobState } from "../api/types";
import { TERMINAL_STATES } from "../api/types";

export type JobStream = {
  state: JobState | null;
  fraction: number;
  message: string;
  logs: string[];
  /** Event time (ms since epoch, 0 when unknown) of each log line. */
  logTimes: number[];
  lastSeq: number;
  done: boolean;
};

export const initialStream: JobStream = {
  state: null, fraction: 0, message: "", logs: [], logTimes: [], lastSeq: -1, done: false,
};

export const MAX_LOG_LINES = 5000;

/** Fold one event into the stream. Events with seq <= lastSeq are ignored (replay dedupe). */
export function reduceEvent(s: JobStream, ev: JobEvent): JobStream {
  if (ev.seq <= s.lastSeq) return s;
  const next: JobStream = { ...s, lastSeq: ev.seq };
  switch (ev.kind) {
    case "state": {
      const st = String(ev.data["state"]) as JobState;
      next.state = st;
      next.done = TERMINAL_STATES.includes(st);
      if (st === "succeeded") next.fraction = 1;
      break;
    }
    case "progress": {
      const f = Number(ev.data["fraction"]);
      if (Number.isFinite(f)) next.fraction = Math.min(1, Math.max(0, f));
      next.message = String(ev.data["message"] ?? "");
      break;
    }
    case "log": {
      const logs = s.logs.concat(String(ev.data["line"] ?? ""));
      const t = Date.parse(ev.ts);
      const times = (s.logTimes ?? []).concat(Number.isFinite(t) ? t : 0);
      next.logs = logs.length > MAX_LOG_LINES ? logs.slice(-MAX_LOG_LINES) : logs;
      next.logTimes =times.length > MAX_LOG_LINES ? times.slice(-MAX_LOG_LINES) : times;
      break;
    }
    default:
      break;
  }
  return next;
}

export function reduceEvents(s: JobStream, evs: JobEvent[]): JobStream {
  return evs.reduce(reduceEvent, s);
}

export function streamFromJob(job: Job): JobStream {
  return reduceEvents({ ...initialStream, state: job.state, done: TERMINAL_STATES.includes(job.state) }, job.events);
}
