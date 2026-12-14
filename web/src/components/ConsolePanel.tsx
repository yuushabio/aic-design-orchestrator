import { useEffect, useMemo, useRef, useState } from "react";
import { ArrowDownToLine, Copy, Trash2 } from "lucide-react";
import { filterEntries, formatEntries, formatTime, groupSections, isWarningSection, jobEntries, LEVELS, mergeEntries, sectionTitle, type ConsoleEntry, type Level } from "../lib/consoleLog";
import type { JobData } from "../lib/useJobData";
import { useConsole } from "../store/console";
import { ui } from "./ui";
import css from "./ConsolePanel.module.css";

/** Live log of the shown job plus the UI's own messages (API errors, runs submitted / finished, warnings). */
export function ConsolePanel({ data }: { data: JobData | null }) {
  const ui_ = useConsole((s) => s.entries);
  const clearUi = useConsole((s) => s.clear);
  const [levels, setLevels] = useState<Set<Level>>(() => new Set(LEVELS));
  const [auto, setAuto] = useState(true);
  const [copied, setCopied] = useState(false);
  // Clear hides the job lines seen so far (the job's own log is not deleted).
  const [cleared, setCleared] = useState<{ job: string | null; n: number }>({ job: null, n: 0 });
  const box = useRef<HTMLDivElement>(null);

  const jobId = data?.jobId ?? null;
  const logs = data?.stream.logs;
  const skip = cleared.job === jobId ? cleared.n : 0;
  const all = useMemo(() => {
    const created = data?.job ? Date.parse(data.job.started_at ?? data.job.created_at) : 0;
    const job = jobId && logs ? jobEntries(jobId, logs, data?.stream.logTimes, Number.isFinite(created) ? created : 0).slice(skip) : [];
    return mergeEntries(job, ui_);
  }, [jobId, logs, data?.stream.logTimes, data?.job, ui_, skip]);
  // section markers are not lines: they head the groups below (kept out of the level filter and the counts)
  const lineEntries = useMemo(() => all.filter((e) => !(e.source === "job" && sectionTitle(e.text) !== null)), [all]);
  const shown = useMemo(() => filterEntries(lineEntries, levels), [lineEntries, levels]);
  const sections = useMemo(() => {
    const keep = new Set(shown.map((e) => e.id));
    return groupSections(all)
      .map((g) => ({ ...g, entries: g.entries.filter((e) => keep.has(e.id)) }))
      .filter((g) => g.entries.length > 0 || (g.title !== null && levels.size === LEVELS.length));
  }, [all, shown, levels]);
  const [folded, setFolded] = useState<Set<string>>(() => new Set());
  const fold = (t: string) => setFolded((s) => { const n = new Set(s); if (n.has(t)) n.delete(t); else n.add(t); return n; });
  const row = (e: ConsoleEntry) => (
    <div key={e.id} className={`${css["line"]} ${css[e.level]}`} data-level={e.level} data-source={e.source}>
      <span className={css["time"]}>{formatTime(e.ts)}</span>
      <span className={css["lvl"]}>{e.level}</span>
      <span className={css["text"]}>{e.text}</span>
    </div>
  );

  useEffect(() => {
    const el = box.current;
    if (auto && el) el.scrollTop = el.scrollHeight;
  }, [shown.length, auto]);

  const toggle = (l: Level) => setLevels((s) => { const n = new Set(s); if (n.has(l)) n.delete(l); else n.add(l); return n; });
  const copy = async () => {
    try { await navigator.clipboard.writeText(formatEntries(shown)); setCopied(true); setTimeout(() => setCopied(false), 1200); } catch { /* clipboard blocked */ }
  };

  return (
    <div className={css["console"]} data-testid="console">
      <div className={css["bar"]} role="toolbar" aria-label="console tools">
        <span className={ui["muted"]}>{jobId ? <>job <span className={ui["mono"]}>{jobId}</span></> : "no job selected"} - {shown.length}{shown.length !== lineEntries.length ? ` of ${lineEntries.length}` : ""} line{lineEntries.length === 1 ? "" : "s"}</span>
        <span className={ui["grow"]} />
        <span className={css["levels"]} role="group" aria-label="levels">
          {LEVELS.map((l) => (
            <button key={l} className={`small ${css[l]}`} aria-pressed={levels.has(l)} onClick={() => toggle(l)}>{l}</button>
          ))}
        </span>
        <button className="small" aria-pressed={auto} onClick={() => setAuto(!auto)} title="Keep the newest line in view"><ArrowDownToLine size={13} /> Autoscroll</button>
        <button className="small" onClick={() => void copy()} title="Copy the shown lines"><Copy size={13} /> {copied ? "Copied" : "Copy"}</button>
        <button className="small" onClick={() => { clearUi(); setCleared({ job: jobId, n: logs?.length ?? 0 }); }} title="Clear the console"><Trash2 size={13} /> Clear</button>
      </div>
      <div ref={box} className={css["lines"]} role="log" aria-label="log" aria-live="off">
        {shown.length === 0 && <div className={ui["muted"]}>{lineEntries.length ? "All lines are filtered out." : "(no log output)"}</div>}
        {sections.map((g, i) => {
          if (g.title === null) return g.entries.map(row);
          const open = !folded.has(g.title);
          const warn = isWarningSection(g.title);
          return (
            <div key={`${g.title}:${i}`} className={`${css["section"]} ${warn ? css["warnSection"] : ""}`} data-section={g.title} data-warning={warn || undefined}>
              <button className={css["sectionHead"]} aria-expanded={open} onClick={() => fold(g.title!)}>
                <span aria-hidden>{open ? "\u25BE" : "\u25B8"}</span> {g.title} <span className={css["count"]}>{g.entries.length}</span>
              </button>
              {open && g.entries.map(row)}
            </div>
          );
        })}
      </div>
    </div>
  );
}
