import { afterAll, beforeAll, beforeEach, expect, it, vi } from "vitest";
import { request } from "../src/services/api";
import { recordStatus, shanghaiDate } from "../src/services/records";
import { ServerRun } from "../src/services/types";
vi.mock("../src/services/api", () => ({
  request: vi.fn(), km: (v: number) => (v / 1000).toFixed(2), duration: (v: number) => String(v), message: (e: Error) => e.message,
}));
let definition: any;
beforeAll(async () => {
  vi.stubGlobal("Page", (p: unknown) => { definition = p; });
  await import("../src/pages/history/index");
});
afterAll(() => vi.unstubAllGlobals());
beforeEach(() => vi.resetAllMocks());
function page() { return { ...definition, data: structuredClone(definition.data), setData(v: object) { Object.assign(this.data, v); } }; }
const summary = { valid_count: 0, invalid_count: 0, replay_count: 0, distance_m: 0, moving_s: 0 };
const run = (id: string) => ({ id, started_at: "2026-11-30T16:00:00Z", state: "completed", snapshot: {}, statistics: null, validity: { status: "invalid", reasons: ["no_effective_distance"] } });
it("uses Shanghai month boundaries and distinguishes saved invalid from valid", () => {
  expect(shanghaiDate("2026-11-30T16:00:00Z")).toBe("2026-12-01 00:00");
  expect(recordStatus(run("invalid") as ServerRun)).toBe("异常");
});
it("ignores the old month's late response including its pagination state", async () => {
  let resolveOld!: (value: unknown) => void;
  vi.mocked(request).mockImplementationOnce(() => new Promise(resolve => { resolveOld = resolve; }));
  const p = page();
  p.data.month = "2026-11";
  const first = p.reload();
  vi.mocked(request).mockResolvedValueOnce({ items: [run("new")], next_offset: null, summary });
  await p.monthChange({ detail: { value: "2026-12" } });
  resolveOld({ items: [run("old")], next_offset: 20, summary });
  await first;
  expect(p.data.items.map((r: any) => r.id)).toEqual(["new"]);
  expect(p.data.next).toBeNull();
  expect(p.data.loading).toBe(false);
});
it("keeps retry offset after failure and does not send concurrent loads", async () => {
  const p = page();
  vi.mocked(request).mockRejectedValueOnce(new Error("offline"));
  await p.reload();
  expect(p.data.next).toBe(0);
  expect(p.data.error).toBe("offline");
  vi.mocked(request).mockResolvedValueOnce({ items: [run("one")], next_offset: 20, summary });
  const first = p.load();
  await p.load(); await first;
  expect(request).toHaveBeenCalledTimes(2);
  expect(p.data.items[0].state).toBe("异常");
  expect(p.data.next).toBe(20);
});
