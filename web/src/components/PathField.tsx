import { useContext, useEffect, useRef, useState } from "react";
import { ChevronRight, File as FileIcon, Folder, FolderOpen, Upload } from "lucide-react";
import { fetchListing, fetchRoots, uploadBatch, type FileRoot, type FsEntry, type FsListing } from "../api/files";
import { DesignContext } from "../lib/designContext";
import { acceptsName, crumbs, formatSize, joinAbs, joinRel, loadRecent, mainUpload, pushRecent, type PathSpec } from "../lib/pathField";
import { describeError } from "../lib/consoleLog";
import { Modal } from "./Modal";
import { ErrorBox, ui } from "./ui";
import css from "./PathField.module.css";

type Props = {
  id: string;
  /** Key the recent paths are stored under (the request field name). */
  field: string;
  value: string;
  onChange: (v: string | undefined) => void;
  spec: PathSpec;
  placeholder?: string;
};

/**
 * A path typed by hand, browsed (a modal over the server's roots) or uploaded (several files at once; the main
 * one fills the field). Long paths get an ellipsis, the full path is in the title; recent paths per field.
 */
export function PathField({ id, field, value, onChange, spec, placeholder }: Props) {
  const design = useContext(DesignContext)?.name ?? null;
  const [browsing, setBrowsing] = useState(false);
  const [recent, setRecent] = useState<string[]>(() => loadRecent(field));
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);
  const [note, setNote] = useState("");
  const fileInput = useRef<HTMLInputElement>(null);
  const set = (v: string) => { onChange(v || undefined); if (v) setRecent(pushRecent(field, v)); };

  const upload = async (files: File[]) => {
    if (!design || files.length === 0) return;
    setBusy(true); setErr(null); setNote("");
    try {
      const r = await uploadBatch(design, files);
      const main = mainUpload(r.files, spec.accept);
      if (main) set(main.path);
      setNote(`Uploaded ${r.files.length} file${r.files.length === 1 ? "" : "s"} to ${r.dir}`);
    } catch (e) { setErr(e); } finally { setBusy(false); if (fileInput.current) fileInput.current.value = ""; }
  };

  return (
    <div className={css["field"]} data-testid={`path-${field}`}>
      <div className={css["row"]}>
        <input id={id} type="text" className={css["input"]} value={value} title={value || undefined} placeholder={placeholder ?? (spec.kind === "dir" ? "/path/to/directory" : "/path/to/file")}
          list={recent.length ? `${id}-recent` : undefined} spellCheck={false}
          onChange={(e) => onChange(e.target.value === "" ? undefined : e.target.value)} onBlur={() => { if (value) setRecent(pushRecent(field, value)); }} />
        {recent.length > 0 && <datalist id={`${id}-recent`}>{recent.map((p) => <option key={p} value={p} />)}</datalist>}
        <button type="button" className="small" onClick={() => setBrowsing(true)} aria-label={`Browse for ${field}`}><FolderOpen size={14} /> Browse...</button>
        {spec.kind === "file" && (
          <>
            <button type="button" className="small" disabled={!design || busy} title={design ? "Upload files into the design and use the main one" : "Open a design to upload files"}
              onClick={() => fileInput.current?.click()} aria-label={`Upload for ${field}`}><Upload size={14} /> Upload...</button>
            {/* no `accept`: companion files (a .sch with its .sym files) have other extensions; the main file is picked by the accept list */}
            <input ref={fileInput} type="file" multiple hidden aria-label={`${field} upload`}
              onChange={(e) => void upload([...(e.target.files ?? [])])} />
          </>
        )}
      </div>
      {note && <div className={`${ui["muted"]} ${css["note"]}`} role="status" title={note}>{note}</div>}
      <ErrorBox error={err} />
      {browsing && <BrowseDialog field={field} design={design} spec={spec} initial={value} onPick={(p) => { set(p); setBrowsing(false); }} onClose={() => setBrowsing(false)} />}
    </div>
  );
}

/** The browser: roots on the left, breadcrumbs and entries (dirs first; double-click enters), accept filter. */
export function BrowseDialog({ field, design, spec, initial, onPick, onClose }: {
  field: string; design: string | null; spec: PathSpec; initial: string; onPick: (path: string) => void; onClose: () => void;
}) {
  const [roots, setRoots] = useState<FileRoot[] | null>(null);
  const [root, setRoot] = useState<FileRoot | null>(null);
  const [path, setPath] = useState("");
  const [listing, setListing] = useState<FsListing | null>(null);
  const [err, setErr] = useState<unknown>(null);
  const [selected, setSelected] = useState<string>("");
  const [onlyAccepted, setOnlyAccepted] = useState(spec.accept.length > 0);

  useEffect(() => {
    let alive = true;
    fetchRoots(design).then((r) => {
      if (!alive) return;
      setRoots(r);
      // open the root holding the current value, else the first
      const hit = initial ? r.find((x) => initial.startsWith(x.path + "/")) : undefined;
      const first = hit ?? r[0] ?? null;
      setRoot(first);
      if (hit && initial) { const rel = initial.slice(hit.path.length + 1); setPath(rel.includes("/") ? rel.slice(0, rel.lastIndexOf("/")) : ""); }
    }, (e) => alive && setErr(e));
    return () => { alive = false; };
  }, [design, initial]);

  useEffect(() => {
    if (!root) return;
    let alive = true;
    setErr(null);
    fetchListing(root.id, path, design).then((l) => alive && setListing(l), (e) => { if (alive) { setErr(e); setListing(null); } });
    return () => { alive = false; };
  }, [root, path, design]);

  const abs = (e: FsEntry) => (listing ? joinAbs(listing.abs, e.name) : e.name);
  const enter = (e: FsEntry) => { if (e.type === "dir") { setPath(joinRel(path, e.name)); setSelected(""); } else onPick(abs(e)); };
  const shown = (listing?.entries ?? []).filter((e) => e.type === "dir" || !onlyAccepted || acceptsName(e.name, spec.accept));
  const pickable = spec.kind === "dir" ? (listing ? listing.abs : "") : selected;

  return (
    <Modal title={`Choose ${spec.kind === "dir" ? "a directory" : "a file"} for ${field}`} onClose={onClose}
      footer={<>
        <span className={`${ui["mono"]} ${css["picked"]}`} title={pickable}>{pickable || (spec.kind === "dir" ? "" : "select a file")}</span>
        <button type="button" onClick={onClose}>Cancel</button>
        <button type="button" className="primary" disabled={!pickable} onClick={() => pickable && onPick(pickable)}>Select</button>
      </>}>
      <div className={css["browser"]}>
        <nav className={css["roots"]} aria-label="roots">
          {roots === null && <div className={ui["muted"]}>Loading...</div>}
          {roots?.length === 0 && <div className={ui["muted"]}>No browsable directories; add `[files] roots` to the config.</div>}
          {roots?.map((r) => (
            <button key={r.id} type="button" className={`${css["root"]} ${root?.id === r.id ? css["rootOn"] : ""}`} title={r.path} aria-pressed={root?.id === r.id}
              onClick={() => { setRoot(r); setPath(""); setSelected(""); }}>{r.label}</button>
          ))}
        </nav>
        <div className={css["pane"]}>
          <div className={css["crumbs"]} aria-label="breadcrumbs">
            {root && crumbs(root.label, path).map((c, i) => (
              <span key={c.path} className={css["crumb"]}>
                {i > 0 && <ChevronRight size={12} />}
                <button type="button" className={css["crumbBtn"]} onClick={() => { setPath(c.path); setSelected(""); }} disabled={c.path === path}>{c.label}</button>
              </span>
            ))}
            {spec.accept.length > 0 && (
              <label className={css["filter"]}><input type="checkbox" checked={onlyAccepted} onChange={(e) => setOnlyAccepted(e.target.checked)} /> only {spec.accept.join(" ")}</label>
            )}
          </div>
          <ErrorBox error={err} />
          {err !== null && err !== undefined && <div className={ui["muted"]}>{describeError(err)}</div>}
          <div className={css["list"]} role="listbox" aria-label="entries">
            {listing && listing.parent !== null && (
              <div role="option" aria-selected={false} className={css["entry"]} onDoubleClick={() => { setPath(listing.parent ?? ""); setSelected(""); }} onClick={() => setSelected("")}>
                <Folder size={14} /><span className={css["name"]}>..</span>
              </div>
            )}
            {shown.map((e) => {
              const p = abs(e);
              const sel = selected === p;
              return (
                <div key={e.name} role="option" aria-selected={sel} className={`${css["entry"]} ${sel ? css["entryOn"] : ""}`} title={p}
                  onClick={() => { if (e.type === "file") setSelected(p); else setSelected(""); }} onDoubleClick={() => enter(e)}>
                  {e.type === "dir" ? <Folder size={14} /> : <FileIcon size={14} />}
                  <span className={css["name"]}>{e.name}</span>
                  <span className={css["size"]}>{formatSize(e.size)}</span>
                  <span className={css["mtime"]}>{e.mtime ? new Date(e.mtime * 1000).toLocaleString() : ""}</span>
                </div>
              );
            })}
            {listing && shown.length === 0 && <div className={`${ui["muted"]} ${css["emptyList"]}`}>Nothing here{onlyAccepted && spec.accept.length ? " (filter on)" : ""}.</div>}
          </div>
        </div>
      </div>
    </Modal>
  );
}
