import { useEffect } from "react";
import { X } from "lucide-react";
import { useConfig } from "../store/config";
import css from "./Toasts.module.css";

export const TOAST_MS = 7000;

/** Short messages in the corner (config reloaded / failed); they fade after a few seconds, errors stay a bit longer. */
export function Toasts() {
  const toasts = useConfig((s) => s.toasts);
  const dismiss = useConfig((s) => s.dismiss);
  useEffect(() => {
    const timers = toasts.map((t) => setTimeout(() => dismiss(t.id), t.level === "error" ? TOAST_MS * 2 : TOAST_MS));
    return () => timers.forEach(clearTimeout);
  }, [toasts, dismiss]);
  if (toasts.length === 0) return null;
  return (
    <div className={css["toasts"]} aria-label="notifications">
      {toasts.map((t) => (
        <div key={t.id} className={`${css["toast"]} ${css[t.level] ?? ""}`} role={t.level === "error" ? "alert" : "status"}>
          <span className={css["text"]}>{t.text}</span>
          <button className="ghost icon small" aria-label="Dismiss" onClick={() => dismiss(t.id)}><X size={14} /></button>
        </div>
      ))}
    </div>
  );
}
