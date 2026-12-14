import { useEffect, useState } from "react";
import { Download } from "lucide-react";
import { api } from "../store/settings";
import type { ArtifactFile } from "../api/types";
import { TEXT_LIMIT } from "../lib/textArtifact";
import { ErrorBox, ui } from "./ui";
import css from "./TextArtifact.module.css";

/** Open by default when the file is small enough to be worth reading at a glance. */
export const OPEN_BELOW = 32 * 1024;

function size(n: number): string {
  return n < 1024 ? `${n} B` : n < 1024 * 1024 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1024 / 1024).toFixed(1)} MB`;
}

/** The (first TEXT_LIMIT bytes of the) text of one artifact, fetched while `active`, with the download link. */
export function TextView({ jobId, file, active = true }: { jobId: string; file: ArtifactFile; active?: boolean }) {
  const [data, setData] = useState<{ text: string; truncated: boolean; size: number } | null>(null);
  const [err, setErr] = useState<unknown>(null);

  useEffect(() => {
    if (!active || data) return;
    let alive = true;
    api.artifactText(jobId, file.name, TEXT_LIMIT).then((d) => { if (alive) setData(d); }, (e: unknown) => { if (alive) setErr(e); });
    return () => { alive = false; };
  }, [active, data, jobId, file.name]);

  return (
    <>
      <ErrorBox error={err} />
      {active && !data && !err && <div className={ui["muted"]}>Loading...</div>}
      {data && (
        <>
          <pre className={css["text"]} aria-label={`text of ${file.name}`}>{data.text || "(empty file)"}</pre>
          <div className={css["foot"]}>
            {data.truncated && <span role="status">Showing the first {size(TEXT_LIMIT)} of {size(data.size)}. </span>}
            <a href={api.artifactUrl(jobId, file.name)} download><Download size={12} /> download{data.truncated ? " the full file" : ""}</a>
          </div>
        </>
      )}
    </>
  );
}

/** One text artifact of a job in a collapsible, scrollable monospace viewer (capped at TEXT_LIMIT bytes). */
export function TextArtifact({ jobId, file }: { jobId: string; file: ArtifactFile }) {
  const [open, setOpen] = useState(file.size <= OPEN_BELOW);
  return (
    <details className={css["wrap"]} open={open} onToggle={(e) => setOpen((e.currentTarget as HTMLDetailsElement).open)}>
      <summary><span className={ui["mono"]}>{file.name}</span> <span className={ui["muted"]}>{size(file.size)}</span></summary>
      <TextView jobId={jobId} file={file} active={open} />
    </details>
  );
}
