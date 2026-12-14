/** Console panel model: job log lines plus UI-side messages, with a level, a time and a source. */

export const LEVELS = ["debug", "info", "warn", "error"] as const;
export type Level = (typeof LEVELS)[number];

export type ConsoleEntry = {
  id: string;
  /** ms since epoch; 0 when unknown (job lines whose event carried no time). */
  ts: number;
  level: Level;
  /** "ui" for messages the page wrote, "job" for lines of a job's log. */
  source: "ui" | "job";
  text: string;
};

/** Guess the level of a log line from its text (tools print "ERROR ...", "warning: ...", Python tracebacks, ...). */
export function classifyLine(line: string): Level {
  if (/\b(error|fatal|critical|exception|traceback|failed)\b/i.test(line)) return "error";
  if (/\bwarn(ing)?\b/i.test(line)) return "warn";
  if (/\bdebug\b/i.test(line)) return "debug";
  return "info";
}

/** Title of a section marker line (`== Header ==`, written by the engine's job log), else null. */
export function sectionTitle(text: string): string | null {
  const m = /^== (.+?) ==$/.exec(text);
  return m ? m[1]! : null;
}

export type Section = { title: string | null; marker: ConsoleEntry | null; entries: ConsoleEntry[] };

/** Group job entries by section marker; lines before any marker and UI messages have no title. */
export function groupSections(entries: ConsoleEntry[]): Section[] {
  const out: Section[] = [];
  let cur: Section | null = null;
  for (const e of entries) {
    const t = e.source === "job" ? sectionTitle(e.text) : null;
    if (t !== null) {
      cur = { title: t, marker: e, entries: [] };
      out.push(cur);
      continue;
    }
    if (e.source === "ui") { out.push({ title: null, marker: null, entries: [e] }); cur = null; continue; }
    if (!cur) { cur = { title: null, marker: null, entries: [] }; out.push(cur); }
    cur.entries.push(e);
  }
  return out;
}

/** A warnings section ("Warnings (2)") is highlighted. */
export const isWarningSection = (title: string | null): boolean => !!title && /^warnings\b/i.test(title);

/** Entries of a job's log; lines without a time inherit the one before them. */
export function jobEntries(jobId: string, logs: string[], times: number[] | undefined, fallbackTs = 0): ConsoleEntry[] {
  let last = fallbackTs;
  return logs.map((text, i) => {
    const t = times?.[i];
    if (t) last = t;
    return { id: `${jobId}:${i}`, ts: last, level: classifyLine(text), source: "job" as const, text };
  });
}

/** UI and job entries in time order (stable: equal times keep their input order, UI messages after job lines). */
export function mergeEntries(job: ConsoleEntry[], ui: ConsoleEntry[]): ConsoleEntry[] {
  return [...job, ...ui]
    .map((e, i) => [e, i] as const)
    .sort((a, b) => a[0].ts - b[0].ts || a[1] - b[1])
    .map(([e]) => e);
}

export function filterEntries(entries: ConsoleEntry[], levels: ReadonlySet<Level>): ConsoleEntry[] {
  return entries.filter((e) => levels.has(e.level));
}

const pad = (n: number) => String(n).padStart(2, "0");

export function formatTime(ts: number): string {
  if (!ts) return "--:--:--";
  const d = new Date(ts);
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

export function formatEntry(e: ConsoleEntry): string {
  return `${formatTime(e.ts)} ${e.level.toUpperCase().padEnd(5)} ${e.text}`;
}

export function formatEntries(entries: ConsoleEntry[]): string {
  return entries.map(formatEntry).join("\n");
}

/** One-line text of an unknown thrown value. */
export function describeError(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}
