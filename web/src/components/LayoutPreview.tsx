import { useEffect, useState } from "react";
import { Image } from "lucide-react";
import { api } from "../store/settings";
import type { LayoutRef } from "../api/types";
import { previewBlocker } from "../lib/stages";
import { ErrorBox, ui } from "./ui";
import lcss from "./LayoutViewer.module.css";

/** On-demand klayout screenshot of the design's layout; canvases of other backends are exported to GDS first. */
export function LayoutPreview({ design, layout }: { design: string; layout: LayoutRef | null }) {
  const [src, setSrc] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);
  const blocker = previewBlocker(layout);
  useEffect(() => () => { if (src) URL.revokeObjectURL(src); }, [src]);

  if (blocker) return <div className={`${ui["muted"]} ${ui["small"]}`}>No preview: {blocker}.</div>;

  const run = async () => {
    setBusy(true); setErr(null);
    try {
      const job = await api.preview(design);
      const res = job.result as { ok?: boolean; messages?: string[]; job?: string; artifact?: string } | null;
      if (job.state !== "succeeded" || !res?.ok || !res.job || !res.artifact) {
        throw new Error(job.error ?? res?.messages?.join("; ") ?? `preview ${job.state}`);
      }
      setSrc(URL.createObjectURL(await api.artifactBlob(res.job, res.artifact)));
    } catch (e) { setErr(e); } finally { setBusy(false); }
  };

  return (
    <div>
      <button onClick={() => void run()} disabled={busy}><Image size={14} /> {busy ? (layout?.kind === "session" ? "Exporting and rendering..." : "Rendering...") : src ? "Refresh preview" : "Preview"}</button>
      <ErrorBox error={err} />
      {src && <img src={src} alt="layout preview" className={lcss["previewImg"]} />}
    </div>
  );
}
