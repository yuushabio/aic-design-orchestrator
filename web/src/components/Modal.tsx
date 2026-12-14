import { useEffect, useRef, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { X } from "lucide-react";
import css from "./Modal.module.css";

/**
 * Minimal accessible dialog: Escape and backdrop close it, focus moves inside on open. Rendered into
 * `document.body`, so it sits above every pane whatever stacking context it was opened from.
 */
export function Modal({ title, onClose, children, footer }: {
  title: string; onClose: () => void; children: ReactNode; footer?: ReactNode;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  useEffect(() => {
    const prev = document.activeElement as HTMLElement | null;
    const first = ref.current?.querySelector<HTMLElement>("input, select, textarea, button:not([data-close])");
    first?.focus();
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") closeRef.current(); };
    document.addEventListener("keydown", key);
    return () => { document.removeEventListener("keydown", key); prev?.focus?.(); };
  }, []);
  return createPortal(
    <div className={css["backdrop"]} onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className={css["dialog"]} role="dialog" aria-modal="true" aria-label={title} ref={ref}>
        <div className={css["head"]}>
          <h3>{title}</h3>
          <button data-close aria-label="Close" onClick={onClose} className={css["x"]}><X size={16} /></button>
        </div>
        <div className={css["body"]}>{children}</div>
        {footer && <div className={css["foot"]}>{footer}</div>}
      </div>
    </div>,
    document.body,
  );
}
