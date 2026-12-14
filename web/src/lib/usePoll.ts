import { useEffect, useRef, useState } from "react";

/** Run `fn` now and every `ms` while mounted (and `enabled`); a changed `nonce` runs it again at once. */
export function usePoll<T>(fn: () => Promise<T>, ms: number, enabled = true, nonce = 0) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<unknown>(null);
  const ref = useRef(fn);
  ref.current = fn;
  useEffect(() => {
    if (!enabled) return;
    let alive = true;
    const tick = () =>
      ref.current().then(
        (d) => { if (alive) { setData(d); setError(null); } },
        (e: unknown) => { if (alive) setError(e); },
      );
    void tick();
    const t = setInterval(() => void tick(), ms);
    return () => { alive = false; clearInterval(t); };
  }, [ms, enabled, nonce]);
  return { data, error };
}
