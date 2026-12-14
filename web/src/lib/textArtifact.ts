/** Artifacts shown inline as text (everything else, e.g. GDS or PNG, stays a download). */
export const TEXT_ARTIFACT = /\.(txt|log|rpt|lvs|drc|lyrdb|rdb|spice|sp|cir|cdl|net|json|csv|md|yaml|yml|toml|xml|out|lis|tcl|py|lef|def|sym|sch|v|sv)$/i;

/** Largest part of a text artifact the page fetches. */
export const TEXT_LIMIT = 256 * 1024;

export function isTextArtifact(name: string): boolean {
  return TEXT_ARTIFACT.test(name);
}
