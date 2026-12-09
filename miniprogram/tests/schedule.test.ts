import { beforeAll, beforeEach, afterAll, expect, it, vi } from "vitest";
import { request } from "../src/services/api";
vi.mock("../src/services/api", () => ({ request: vi.fn(), message: (e: Error) => e.message }));
let definition: any;
beforeAll(async () => {
  vi.stubGlobal("Page", (v: any) => { definition = v; });
  vi.stubGlobal("wx", { showModal: (o: any) => o.success({ confirm: true }) });
  await import("../src/pages/schedule/index");
});
afterAll(() => vi.unstubAllGlobals());
beforeEach(() => vi.clearAllMocks());
function page() { const p = { ...definition, data: structuredClone(definition.data), setData(v: any) { Object.assign(this.data, v); } }; p.reset(); return p; }
it("retries a draft after a lost response with the same identity", async () => {
  const p = page(); Object.assign(p.data, { name: "test", goal: "goal", entries: [{date:"2026-12-10",kind:"train",distance:"1000",minutes:""}] });
  vi.mocked(request).mockRejectedValueOnce(new Error("offline"));
  await p.save(); const first: any = vi.mocked(request).mock.calls[0][2];
  vi.mocked(request).mockResolvedValueOnce({}).mockResolvedValueOnce({items:[],next_offset:null});
  await p.save(); const second: any = vi.mocked(request).mock.calls[1][2];
  expect(second.request_key).toBe(first.request_key);
  expect(second.items[0].target.duration_s).toBe(null);
});
it("confirms using the draft's base versions, never the latest plan counters", async () => {
  const p = page(); p.data.plans=[{id:"p", content_version:5,schedule_version:8,versions:[{id:"v",based_content_version:2,based_schedule_version:3}]}];
  vi.mocked(request).mockRejectedValueOnce(new Error("PLAN_VERSION_CONFLICT"));
  await p.confirm({currentTarget:{dataset:{plan:"p",version:"v"}}});
  expect(vi.mocked(request).mock.calls[0][2]).toMatchObject({expected_content_version:2,expected_schedule_version:3});
  expect(p.data.error).toContain("CONFLICT");
});
it("edits dates from the current schedule rather than original version dates", () => {
  const p=page(); p.data.plans=[{id:"p",name:"plan",content_version:1,schedule_version:4,versions:[{version:1,goal:"goal"}],items:[{date:"2026-12-13",original_date:"2026-12-10",kind:"train",target:{distance_m:1200}}]}];
  p.edit({currentTarget:{dataset:{id:"p"}}});
  expect(p.data.entries[0].date).toBe("2026-12-13"); expect(p.data.scheduleVersion).toBe(4);
});
