import type { LayoutViewData } from "../lib/layoutView";
import {
  cacheClear, cacheDropSource, cacheGet, cacheKeys, cachePut, dataSignature, estimateBytes, MAX_BYTES, MAX_ENTRIES, viewKey,
} from "../lib/viewCache";

const dump = (over: Partial<LayoutViewData> = {}, coords = 8): LayoutViewData => ({
  dbu: 0.001, cell: "TOP", tops: ["TOP"], cells: [{ name: "TOP", children: [] }], bbox: [0, 0, 100, 100],
  layers: [{ key: "1/0", layer: 1, datatype: 0, name: "M1", color: "#fff", frame: "#fff", pattern: "solid", boxes: new Array(coords).fill(1), polys: [], count: coords / 4 }],
  labels: [], total_shapes: 2, shown_shapes: 2, truncated: false, ...over,
});

describe("layout view data cache", () => {
  it("hits on the same source, cell, limit and version", () => {
    const d = dump();
    cachePut(viewKey("r:d/00001-a", null, 200000, ""), d);
    expect(cacheGet(viewKey("r:d/00001-a", null, 200000, ""))).toBe(d);
  });

  it("misses when the version, the cell, the limit or the source differ", () => {
    cachePut(viewKey("d:d1", null, 200000, "u1|layoutA"), dump());
    expect(cacheGet(viewKey("d:d1", null, 200000, "u2|layoutA"))).toBeNull(); // the design changed
    expect(cacheGet(viewKey("d:d1", null, 200000, "u1|layoutB"))).toBeNull(); // another layout
    expect(cacheGet(viewKey("d:d1", "SUB", 200000, "u1|layoutA"))).toBeNull();
    expect(cacheGet(viewKey("d:d1", null, 1_000_000, "u1|layoutA"))).toBeNull();
    expect(cacheGet(viewKey("r:d1/00002-b", null, 200000, "u1|layoutA"))).toBeNull(); // a new job is a new source
    expect(cacheGet(viewKey("d:d1", null, 200000, "u1|layoutA"))).not.toBeNull();
  });

  it("evicts the least recently used entry beyond the entry cap", () => {
    for (let i = 0; i < MAX_ENTRIES; i++) cachePut(`k${i}`, dump());
    expect(cacheKeys()).toHaveLength(MAX_ENTRIES);
    cacheGet("k0"); // k0 is now the most recently used; k1 is the oldest
    cachePut("new", dump());
    expect(cacheKeys()).toHaveLength(MAX_ENTRIES);
    expect(cacheGet("k1")).toBeNull();
    expect(cacheGet("k0")).not.toBeNull();
    expect(cacheGet("new")).not.toBeNull();
  });

  it("evicts by memory: big dumps push out the oldest ones", () => {
    const big = () => dump({}, Math.ceil(MAX_BYTES / 8 / 2.5)); // about 40 % of the cap each
    cachePut("a", big());
    cachePut("b", big());
    expect(estimateBytes(big())).toBeGreaterThan(MAX_BYTES * 0.3);
    cachePut("c", big()); // 3 x 40 % > cap: the oldest goes
    expect(cacheGet("a")).toBeNull();
    expect(cacheGet("b")).not.toBeNull();
    expect(cacheGet("c")).not.toBeNull();
    cacheClear();
    cachePut("huge", dump({}, Math.ceil(MAX_BYTES / 8) * 2)); // one dump over the cap still stays (it is on screen)
    expect(cacheGet("huge")).not.toBeNull();
  });

  it("drops a source with all its cells and versions, and puts over an existing key without duplicating", () => {
    cachePut(viewKey("d:d1", null, 1, "v1"), dump());
    cachePut(viewKey("d:d1", "SUB", 1, "v1"), dump());
    cachePut(viewKey("d:d2", null, 1, "v1"), dump());
    cachePut(viewKey("d:d2", null, 1, "v1"), dump());
    expect(cacheKeys()).toHaveLength(3);
    cacheDropSource("d:d1");
    expect(cacheKeys()).toEqual([viewKey("d:d2", null, 1, "v1")]);
  });

  it("tells whether a refresh brought anything new", () => {
    expect(dataSignature(dump())).toBe(dataSignature(dump()));
    expect(dataSignature(dump())).not.toBe(dataSignature(dump({ shown_shapes: 3 })));
    expect(dataSignature(dump())).not.toBe(dataSignature(dump({ bbox: [0, 0, 100, 200] })));
  });
});
