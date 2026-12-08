import { describe, it, expect } from "vitest";
import { runMap, MAP_POINT_LIMIT } from "../src/services/run-map";
import { Point, RunEvent } from "../src/services/types";
import { replayCases } from "../src/dev/fixtures.generated";

const start = Date.parse("2026-11-27T02:00:00Z");
const point = (seq: number, seconds = seq * 5): Point => ({
  seq, latitude: 30, longitude: 120 + seq * 0.00001,
  accuracy: 5, collected_at: new Date(start + seconds * 1000).toISOString(),
});

describe("live run map preview", () => {
  it("has no invented map location when there is no venue and no GPS", () => {
    expect(runMap([], []).center).toBeUndefined();
    expect(runMap([], []).lines).toEqual([]);
  });
  it("can display the venue before location authorization succeeds", () => {
    const boundary = [{ latitude: 30, longitude: 120 }, { latitude: 30.001, longitude: 120 }, { latitude: 30, longitude: 120.001 }];
    const map = runMap([], [], { boundary });
    expect(map.center?.latitude).toBeCloseTo(30.0005, 8);
    expect(map.center?.longitude).toBeCloseTo(120.0005, 8);
    expect(map.boundary).toEqual(boundary);
    expect(map.latest).toBeUndefined();
  });
  it("renders the fixed 200m replay as one closed route without modifying raw points", () => {
    const points = replayCases.square.points.map((p) => ({ ...p, collected_at: new Date(start + p.offset_s * 1000).toISOString() }));
    const before = JSON.stringify(points);
    const map = runMap(points, []);
    expect(map.lines).toHaveLength(1);
    expect(map.lines[0].points).toHaveLength(5);
    expect(map.lines[0].points[0]).toEqual(map.lines[0].points[4]);
    expect(map.latest?.seq).toBe(5);
    expect(JSON.stringify(points)).toBe(before);
  });
  it.each(["pause", "resume", "hide", "show", "location_gap"] as const)("never connects across a %s event", (kind) => {
    const event: RunEvent = { seq: 1, event_id: "gap", kind, occurred_at: new Date(start + 12000).toISOString() };
    const map = runMap([point(1), point(2), point(3), point(4)], [event]);
    expect(map.lines.map((line) => line.points.length)).toEqual([2, 2]);
  });
  it("keeps missing sequences and long recording gaps as separate segments", () => {
    expect(runMap([point(1), point(2), point(4), point(5)], []).lines).toHaveLength(2);
    expect(runMap([point(1), point(2), point(3, 40), point(4, 45)], []).lines).toHaveLength(2);
  });
  it("does not draw inaccurate, invalid, backwards-time or jumping points", () => {
    for (const invalid of [
      { ...point(3), accuracy: 100 },
      { ...point(3), latitude: NaN },
      { ...point(3), latitude: 91 },
      { ...point(3), longitude: 180.1 },
      { ...point(3), longitude: 121 },
      point(3, 1),
    ]) {
      const map = runMap([point(1), point(2), invalid, point(4), point(5)], []);
      expect(map.lines.map((line) => line.points.length)).toEqual([2, 2]);
      expect(map.latest?.seq).toBe(5);
    }
  });
  it("bounds the preview without deleting any complete local recording", () => {
    const points = Array.from({ length: MAP_POINT_LIMIT + 100 }, (_, i) => point(i + 1));
    const map = runMap(points, []);
    expect(map.truncated).toBe(true);
    expect(map.lines[0].points).toHaveLength(MAP_POINT_LIMIT);
    expect(map.latest?.seq).toBe(points.length);
    expect(points).toHaveLength(MAP_POINT_LIMIT + 100);
  });
});
