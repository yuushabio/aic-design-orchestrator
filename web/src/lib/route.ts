import { useEffect, useState } from "react";

export type Route = {
  /** "design" | "jobs" | "backends" | "settings" | "console" | "home" (or any legacy page name) */
  page: string;
  arg: string | null;
  query: URLSearchParams;
  /** Only for page === "design": `#/d/<design>/<stage>[/<action>]` */
  design: string | null;
  stage: string | null;
  action: string | null;
};

export function parseHash(hash: string): Route {
  const raw = hash.replace(/^#\/?/, "");
  const [path = "", qs = ""] = raw.split("?");
  const parts = path.split("/").filter((p, i) => p !== "" || i > 0);
  const [first = "", ...rest] = parts;
  const dec = (s: string | undefined): string | null => (s ? decodeURIComponent(s) : null);
  const base = { query: new URLSearchParams(qs), design: null, stage: null, action: null };
  if (first === "d") {
    return { ...base, page: "design", arg: null, design: dec(rest[0]), stage: dec(rest[1]), action: dec(rest[2]) };
  }
  return {
    ...base,
    page: first || "home",
    arg: rest.length ? decodeURIComponent(rest.join("/")) : null,
  };
}

export function designHref(design: string, stage?: string, action?: string): string {
  let h = `#/d/${encodeURIComponent(design)}`;
  if (stage) h += `/${encodeURIComponent(stage)}`;
  if (stage && action) h += `/${encodeURIComponent(action)}`;
  return h;
}

export function navigate(to: string): void {
  location.hash = to.startsWith("#") ? to : `#/${to.replace(/^\//, "")}`;
}

export function useRoute(): Route {
  const [r, setR] = useState(() => parseHash(location.hash));
  useEffect(() => {
    const h = () => setR(parseHash(location.hash));
    window.addEventListener("hashchange", h);
    return () => window.removeEventListener("hashchange", h);
  }, []);
  return r;
}
