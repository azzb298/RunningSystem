import { beforeAll, beforeEach, afterEach, afterAll, expect, it, vi } from "vitest";
import { request } from "../src/services/api";
// Partial mock: keep real km/duration/pace/message/toast/session helpers and
// override only the network entry point.
vi.mock("../src/services/api", async (original) => {
  const real = await original<typeof import("../src/services/api")>();
  return { ...real, request: vi.fn() };
});
vi.mock("../src/services/features", async (original) => {
  const real = await original<typeof import("../src/services/features")>();
  return { ...real, features: vi.fn() };
});
import { features } from "../src/services/features";

let definition: any;
let resultDefinition: any;
let storage: Record<string, any>;
let modal: boolean;
let navigated: string[];
const pages: any[] = [];

beforeAll(async () => {
  vi.stubGlobal("Page", (v: any) => { if (v.data && "canFeedback" in v.data) resultDefinition = v; else definition = v; });
  await import("../src/pages/schedule/index");
  await import("../src/pages/result/index");
});
afterAll(() => vi.unstubAllGlobals());
beforeEach(() => {
  vi.clearAllMocks();
  vi.useRealTimers();
  storage = { "session:v2": { subject_id: "student-a" } };
  modal = true;
  navigated = [];
  vi.stubGlobal("wx", {
    showModal: (o: any) => o.success({ confirm: modal }),
    getStorageSync: (k: string) => storage[k],
    setStorageSync: (k: string, v: any) => { storage[k] = v; },
    removeStorageSync: (k: string) => { delete storage[k]; },
    navigateTo: (o: any) => navigated.push(o.url),
    showToast: () => undefined,
  });
  vi.mocked(features).mockResolvedValue({ plans: false, assistant: false, fortune: false, pet: false, school_header: false, plan_generation: true, run_feedback: true });
});
// Page objects hold handler functions; clone data only (never structuredClone the page itself).
function page(options: Record<string, string> = {}) {
  const p: any = { ...definition, data: JSON.parse(JSON.stringify(definition.data)), setData(v: any) { Object.assign(this.data, v); } };
  pages.push(p);
  p.onLoad(options);
  return p;
}
function resultPage(id: string) {
  const r: any = { ...resultDefinition, data: JSON.parse(JSON.stringify(resultDefinition.data)), setData(v: any) { Object.assign(this.data, v); } };
  pages.push(r);
  r.onLoad({ id });
  return r;
}
async function settle() { await new Promise((r) => setTimeout(r, 0)); await new Promise((r) => setTimeout(r, 0)); await new Promise((r) => setTimeout(r, 0)); }
const constraintsForm = (p: any) => Object.assign(p.data, {
  name: "寒假计划", goal: "每周三次慢跑",
  startDate: "2026-12-10", endDate: "2026-12-20",
  availableDates: ["2026-12-10", "2026-12-12", "2026-12-15"], restDates: ["2026-12-14"],
  maxDistance: "5000", maxMinutes: "30", maxConsecutive: "2", fullCoverage: false,
});
const readyJob = (over: Record<string, any> = {}) => ({
  id: "job-1", kind: "generate", state: "ready", decision: "pending", plan_id: "plan-1",
  draft_version_id: "draft-1", created_at: "2026-12-09T01:00:00Z", reason: "按你的可用日期安排",
  missing_evidence: false,
  result: { version_id: "draft-1", citations: ["chunk-b"], items: [], reason: "按你的可用日期安排", missing_evidence: false },
  before: { delay_days: 2, items: [
    { date: "2026-12-08", kind: "train", completed: true, target: { distance_m: 3000 } },
    { date: "2026-12-10", kind: "train", completed: false, target: { distance_m: 3000, duration_s: 1200 } },
    { date: "2026-12-11", kind: "rest", completed: false, target: null },
  ] },
  after: { items: [
    { date: "2026-12-08", kind: "train", completed: true, target: { distance_m: 3000 } },
    { date: "2026-12-10", kind: "train", target: { distance_m: 4000, duration_s: 1500 } },
    { date: "2026-12-12", kind: "train", target: { distance_m: 3000, duration_s: 1200 } },
    { date: "2026-12-14", kind: "rest", target: null },
  ] },
  citations: [
    { chunk_id: "chunk-a", source_key: "学校文件A", version: "2", source_url: "https://example.edu/a", body: "未被使用的检索内容" },
    { chunk_id: "chunk-b", source_key: "学校文件B", version: "3", source_url: "https://example.edu/b", body: "被引用的证据正文" },
  ],
  input_snapshot: { base_content_version: 4, base_schedule_version: 9, goal: "每周三次慢跑" },
  ...over,
});
function mockPlanList(plans: any[] = []) { return { items: plans, next_offset: null }; }
function routeGet(map: (path: string, offset: number) => any) {
  vi.mocked(request).mockImplementation((async (method: string, path: string) => {
    const offset = Number(new URLSearchParams(path.split("?")[1] || "").get("offset") || 0);
    const handler = map(path.split("?")[0], offset);
    if (handler instanceof Error) throw handler;
    return handler;
  }) as any);
}
function posts() { return vi.mocked(request).mock.calls.filter((c) => c[0] === "POST"); }
function paths() { return vi.mocked(request).mock.calls.map((c) => String(c[1])); }
function stopAll() { for (const p of pages) { try { p.onUnload?.(); } catch { /* ignore */ } } pages.length = 0; }

it("builds the generation payload from explicit user choices with integer-second caps", async () => {
  routeGet((path) => path === "/me/personal-plans" ? mockPlanList() : { items: [], next_offset: null });
  const p = page();
  await settle();
  constraintsForm(p);
  vi.mocked(request).mockResolvedValueOnce({ job_id: "job-9", state: "pending", plan_id: "plan-9" });
  await p.generate();
  const call = posts()[0];
  expect(call[1]).toBe("/me/personal-plans:generate");
  expect(call[2]).toMatchObject({
    name: "寒假计划", goal: "每周三次慢跑",
    constraints: {
      start_date: "2026-12-10", end_date: "2026-12-20",
      allowed_training_dates: ["2026-12-10", "2026-12-12", "2026-12-15"],
      rest_dates: ["2026-12-14"],
      max_session_distance_m: 5000,
      max_session_duration_s: 1800,
      max_consecutive_training_days: 2,
      require_full_coverage: false,
    },
  });
  expect((call[2] as any).constraints.max_session_duration_s % 1).toBe(0);
  expect((call[2] as any).request_key).toMatch(/^[0-9a-f-]{36}$/);
  expect(p.data.focusJob).toBe("job-9");
  expect(storage["schedule:jobs:v1"]).toBe("job-9");
});

it("keeps the end date blank (no assumed cycle) and rejects calendar-invalid dates", async () => {
  routeGet(() => mockPlanList());
  const p = page();
  await settle();
  expect(p.data.startDate).toMatch(/^\d{4}-\d{2}-\d{2}$/);
  expect(p.data.endDate).toBe("");
  p.pickDate({ currentTarget: { dataset: { field: "startDate" } }, detail: { value: "2026-12-01" } });
  expect(p.data.endDate).toBe("");
  // Valid name/goal so the ONLY missing input is the end date.
  p.data.name = "寒假计划"; p.data.goal = "每周三次慢跑";
  await p.generate();
  expect(p.data.error).toContain("结束日期");
  expect(posts()).toHaveLength(0);
  p.data.endDate = "2026-12-20";
  p.data.availableDates = ["2026-02-30"];
  p.data.maxDistance = "5000"; p.data.maxMinutes = "30"; p.data.maxConsecutive = "2";
  await p.generate();
  expect(p.data.error).toMatch(/有效|日历日期/);
  expect(posts()).toHaveLength(0);
  // Real out-of-interval date is still rejected and never sent.
  p.data.availableDates = ["2026-12-30"];
  await p.generate();
  expect(p.data.error).toContain("区间");
  expect(posts()).toHaveLength(0);
  p.data.availableDates = ["2026-12-15"];
  p.pickDate({ currentTarget: { dataset: { field: "startDate" } }, detail: { value: "2026-12-10" } });
  p.fillInterval();
  expect(p.data.availableDates).toContain("2026-12-10");
  expect(p.data.availableDates).toContain("2026-12-20");
  p.data.restDates = ["2026-12-12"];
  p.fillInterval();
  expect(p.data.availableDates).not.toContain("2026-12-12");
  p.fillInterval();
  expect(new Set(p.data.availableDates).size).toBe(p.data.availableDates.length);
});

it("blocks generation client-side on invalid units and non-positive caps without calling the API", async () => {
  routeGet(() => mockPlanList());
  const p = page();
  await settle();
  constraintsForm(p);
  p.data.maxMinutes = "0";
  await p.generate();
  expect(posts()).toHaveLength(0);
  expect(p.data.error).toContain("正数");
  p.data.maxMinutes = "12.5"; p.data.maxDistance = "Infinity";
  await p.generate();
  expect(p.data.error).toContain("正数");
  p.data.maxDistance = "4000"; p.data.availableDates = ["2026-12-30"];
  await p.generate();
  expect(p.data.error).toContain("区间");
  p.data.availableDates = []; await p.generate();
  expect(p.data.error).toContain("可用训练日期");
  expect(posts()).toHaveLength(0);
});

it("gates AI controls behind plan_generation but keeps manual drafts usable when off", async () => {
  vi.mocked(features).mockResolvedValue({ plans: false, assistant: false, fortune: false, pet: false, school_header: false, plan_generation: false, run_feedback: false });
  routeGet(() => mockPlanList());
  const p = page();
  await settle();
  expect(p.data.ai).toBe(false);
  await p.generate(); await p.adjust();
  expect(posts()).toHaveLength(0);
  expect(paths().some((x) => x.includes("assistant-jobs"))).toBe(false);
  Object.assign(p.data, { name: "手工", goal: "目标", entries: [{ date: "2026-12-10", kind: "train", distance: "1000", minutes: "" }] });
  vi.mocked(request).mockResolvedValueOnce({});
  await p.save();
  expect(posts().find((c) => c[1] === "/me/personal-plans/drafts")).toBeTruthy();
});

it("reuses request_key after a lost response for identical input and only rotates it when input changes", async () => {
  routeGet(() => mockPlanList());
  const p = page();
  await settle();
  constraintsForm(p);
  vi.mocked(request).mockRejectedValueOnce(new Error("网络不可用，请检查本地服务。已保存的运动数据仍保留。"));
  await p.generate();
  expect(p.data.error).toContain("网络不可用");
  const first = (posts()[0][2] as any).request_key;
  vi.mocked(request).mockResolvedValueOnce({ job_id: "job-1", state: "pending", plan_id: "plan-1" });
  await p.generate();
  expect((posts()[1][2] as any).request_key).toBe(first);
  p.data.maxDistance = "6000";
  vi.mocked(request).mockResolvedValueOnce({ job_id: "job-2", state: "pending", plan_id: "plan-2" });
  await p.generate();
  expect((posts()[2][2] as any).request_key).not.toBe(first);
  await p.refreshJob("job-1", true);
});

it("keeps separate idempotency keys for interleaved manual drafts and AI generation", async () => {
  routeGet(() => mockPlanList());
  const p = page();
  await settle();
  constraintsForm(p);
  Object.assign(p.data, { entries: [{ date: "2026-12-10", kind: "train", distance: "1000", minutes: "" }] });
  // AI request loses its response.
  vi.mocked(request).mockRejectedValueOnce(new Error("网络不可用"));
  await p.generate();
  const aiKey = (posts()[0][2] as any).request_key;
  // Manual draft loses its response too.
  vi.mocked(request).mockImplementationOnce((async (m: string, path: string) => { if (m === "POST") throw new Error("网络不可用"); }) as any);
  const manualPending = p.save();
  await manualPending;
  const manualKey = (posts()[1][2] as any).request_key;
  expect(posts()[1][1]).toBe("/me/personal-plans/drafts");
  expect(manualKey).not.toBe(aiKey);
  // Retrying each keeps its own key.
  routeGet(() => mockPlanList());
  vi.mocked(request).mockResolvedValueOnce({ job_id: "job-5", state: "pending", plan_id: "plan-5" });
  await p.generate();
  expect((posts().at(-1)![2] as any).request_key).toBe(aiKey);
  vi.mocked(request).mockResolvedValueOnce({});
  await p.save();
  expect((posts().at(-1)![2] as any).request_key).toBe(manualKey);
  expect((posts().at(-1)![1])).toBe("/me/personal-plans/drafts");
});

it("prevents duplicate submits while a request is busy", async () => {
  routeGet(() => mockPlanList());
  const p = page();
  await settle();
  constraintsForm(p);
  let release: (v: any) => void = () => undefined;
  vi.mocked(request).mockImplementationOnce(((m: string, path: string) => path.endsWith(":generate") ? new Promise((r) => { release = r; }) : Promise.resolve(mockPlanList())) as any);
  const running = p.generate();
  await p.generate();
  expect(posts()).toHaveLength(1);
  release({ job_id: "job-1", state: "pending", plan_id: "plan-1" });
  await running;
  expect(p.data.loading).toBe(false);
});

it("shows 202 pending job and stops bounded polling on onUnload", async () => {
  vi.useFakeTimers();
  routeGet((path) => path === "/me/personal-plans" ? mockPlanList() : { items: [], next_offset: null });
  const p = page();
  await vi.advanceTimersByTimeAsync(0);
  constraintsForm(p);
  vi.mocked(request).mockResolvedValueOnce({ job_id: "job-1", state: "pending", plan_id: "plan-1" });
  await p.generate();
  expect(p.data.cards[0].stateLabel).toBe("排队中");
  expect(Object.keys(p.data.follow)).toContain("job-1");
  vi.mocked(request).mockImplementation((async (m: string, path: string) => {
    if (path === "/me/assistant-jobs/job-1") return { id: "job-1", kind: "generate", state: "processing", decision: "pending", plan_id: "plan-1", created_at: "2026-12-09T01:00:00Z" };
    if (path.startsWith("/me/assistant-jobs")) return { items: [], next_offset: null };
    return mockPlanList();
  }) as any);
  await vi.advanceTimersByTimeAsync(5000);
  const polls = vi.mocked(request).mock.calls.filter((c) => c[1] === "/me/assistant-jobs/job-1").length;
  expect(polls).toBeGreaterThanOrEqual(1);
  expect(p.data.cards[0].stateLabel).toBe("生成中");
  p.onUnload();
  expect(Object.keys(p.data.follow)).toHaveLength(0);
  const afterUnload = vi.mocked(request).mock.calls.length;
  await vi.advanceTimersByTimeAsync(120000);
  expect(vi.mocked(request).mock.calls.length).toBe(afterUnload);
});

it("caps automatic polling at 30 GETs per job even when it stays processing", async () => {
  vi.useFakeTimers();
  // The owner list carries the focus job (all states), so recovery finds it
  // without any direct per-job GET of its own.
  const processingJob = () => ({ id: "job-long", kind: "generate", state: "processing", decision: "pending", plan_id: "plan-1", created_at: "2026-12-09T01:00:00Z" });
  routeGet((path) => path === "/me/personal-plans" ? mockPlanList() : { items: [processingJob()], next_offset: null });
  const p = page();
  await vi.advanceTimersByTimeAsync(0);
  constraintsForm(p);
  vi.mocked(request).mockResolvedValueOnce({ job_id: "job-long", state: "processing", plan_id: "plan-1" });
  await p.generate();
  vi.mocked(request).mockImplementation((async (m: string, path: string) => {
    if (path === "/me/assistant-jobs/job-long") return processingJob();
    if (path.startsWith("/me/assistant-jobs")) return { items: [processingJob()], next_offset: null };
    return mockPlanList();
  }) as any);
  await vi.advanceTimersByTimeAsync(40 * 30000);
  const polls = vi.mocked(request).mock.calls.filter((c) => c[1] === "/me/assistant-jobs/job-long").length;
  // The attempts counter is REQUIRED: it is what keeps follow() from
  // restarting the loop after the cap is reached.
  expect(polls).toBe(30);
  // The cap counter is retained while hidden from the timer: it is what keeps
  // follow() from restarting the loop, but no timer remains.
  expect(p.data.follow["job-long"]).toMatchObject({ attempts: 30 });
  expect(p.data.follow["job-long"].timer).toBeUndefined();
  expect(vi.getTimerCount()).toBe(0);
  const settled = vi.mocked(request).mock.calls.length;
  // An hour later nothing restarts automatically, even if follow/recover run.
  await vi.advanceTimersByTimeAsync(3600000);
  p.follow();
  await p.recover();
  await vi.advanceTimersByTimeAsync(3600000);
  expect(vi.mocked(request).mock.calls.filter((c) => c[1] === "/me/assistant-jobs/job-long").length).toBe(30);
  expect(vi.getTimerCount()).toBe(0);
  // Only the single recovery list GET happened; no direct focus GET and no
  // per-job loop restarted.
  expect(vi.mocked(request).mock.calls.slice(settled).every((c) => c[1] === "/me/assistant-jobs?limit=50&offset=0")).toBe(true);
  expect(vi.mocked(request).mock.calls.slice(settled).some((c) => c[1] === "/me/assistant-jobs/job-long")).toBe(false);
  expect(vi.mocked(request).mock.calls.length).toBeGreaterThan(settled);
  vi.useRealTimers();
});

it("ignores a GET landing after hide and never restarts a timer from manual or POST responses", async () => {
  routeGet((path) => path === "/me/personal-plans" ? mockPlanList() : { items: [{ id: "job-h", kind: "generate", state: "pending", decision: "pending", plan_id: null, draft_version_id: null, created_at: "2026-12-09T01:00:00Z" }], next_offset: null });
  const p = page();
  await settle();
  expect(Object.keys(p.data.follow)).toContain("job-h");
  let release: (v: any) => void = () => undefined;
  vi.mocked(request).mockImplementationOnce((() => new Promise((r) => { release = r; })) as any);
  const inflight = p.refreshJob("job-h", true);
  p.onHide();
  expect(Object.keys(p.data.follow)).toHaveLength(0);
  release({ id: "job-h", kind: "generate", state: "processing", decision: "pending", plan_id: null, created_at: "2026-12-09T01:00:00Z" });
  await inflight;
  expect(Object.keys(p.data.follow)).toHaveLength(0);
  p.data.jobs = [];
  p.data.follow = {};
  p.data.capabilitiesLoaded = true;
  constraintsForm(p);
  vi.mocked(request).mockResolvedValueOnce({ job_id: "job-new", state: "pending", plan_id: "plan-new" });
  await p.generate();
  expect(Object.keys(p.data.follow)).toHaveLength(0);
  await settle();
  expect(paths().filter((x) => x === "/me/assistant-jobs/job-h").length).toBe(1);
});

it("recovers pending and ready jobs across reload from the paginated owner list", async () => {
  routeGet((path, offset) => {
    if (path === "/me/personal-plans") return mockPlanList([{ id: "plan-1", name: "计划", status: "active", content_version: 4, schedule_version: 9, delay_days: 2, items: [], versions: [] }]);
    if (path === "/me/assistant-jobs" && offset === 0) return { items: [{ id: "job-r", kind: "generate", state: "processing", decision: "pending", plan_id: null, draft_version_id: null, created_at: "2026-12-09T02:00:00Z" }], next_offset: 50 };
    if (path === "/me/assistant-jobs" && offset === 50) return { items: [readyJob({ kind: "adjust" })], next_offset: null };
    return { id: "job-r", kind: "generate", state: "processing", decision: "pending", plan_id: null, draft_version_id: null, created_at: "2026-12-09T02:00:00Z" };
  });
  const p = page();
  await settle();
  // Paging is bounded: only the first page is automatic, the older page needs
  // the explicit control.
  expect(paths()).not.toContain("/me/assistant-jobs?limit=50&offset=50");
  expect(p.data.jobs.map((j: any) => j.id)).toEqual(["job-r"]);
  expect(p.data.focusJob).toBe("job-r");
  expect(p.data.moreJobs).toBe(50);
  await p.nextJobs();
  expect(paths()).toContain("/me/assistant-jobs?limit=50&offset=50");
  expect(p.data.jobs.map((j: any) => j.id)).toEqual(["job-r", "job-1"]);
  const ready = p.data.cards.find((c: any) => c.id === "job-1");
  expect(ready.stateLabel).toBe("待你确认");
  expect(ready.base).toContain("内容 v4");
  expect(ready.base).toContain("日程 v9");
});

it("recovers jobs beyond the first page with bounded load-more and a direct GET for a persisted focus job", async () => {
  const job = (id: string, at: string, over: Record<string, any> = {}) => ({ id, kind: "generate", state: "pending", decision: "pending", plan_id: null, draft_version_id: null, created_at: at, ...over });
  storage["schedule:jobs:v1"] = "job-old";
  storage["schedule:jobs:v1:user"] = "student-a";
  routeGet((path, offset) => {
    if (path === "/me/personal-plans") return mockPlanList();
    if (path === "/me/assistant-jobs") {
      if (offset === 0) return { items: [job("job-a", "2026-12-09T03:00:00Z")], next_offset: 1 };
      if (offset === 1) return { items: [job("job-b", "2026-12-09T02:00:00Z")], next_offset: 2 };
      if (offset === 2) return { items: [job("job-c", "2026-12-09T01:00:00Z")], next_offset: null };
    }
    if (path === "/me/assistant-jobs/job-old") return job("job-old", "2025-01-01T00:00:00Z", { state: "ready", draft_version_id: "d-old", plan_id: "plan-1", input_snapshot: { base_content_version: 2, base_schedule_version: 3 } });
    return job("job-c", "2026-12-09T01:00:00Z");
  });
  const p = page();
  await settle();
  // Only the first page is automatic; the rest needs an explicit control.
  expect(paths().filter((x) => x.startsWith("/me/assistant-jobs?")).length).toBe(1);
  // The direct GET for the persisted focus job merges it immediately, in date order.
  expect(paths()).toContain("/me/assistant-jobs/job-old");
  expect(p.data.jobs.map((j: any) => j.id)).toEqual(["job-a", "job-old"]);
  expect(p.data.focusJob).toBe("job-old");
  expect(p.data.moreJobs).toBe(1);
  await p.nextJobs(); await settle();
  expect(p.data.moreJobs).toBe(2);
  await p.nextJobs(); await settle();
  expect(p.data.moreJobs).toBeNull();
  expect(p.data.jobs.map((j: any) => j.id)).toEqual(["job-a", "job-b", "job-c", "job-old"]);
  expect(p.data.cards.find((c: any) => c.id === "job-old").stateLabel).toBe("待你确认");
  expect(p.data.loadingMoreJobs).toBe(false);
  p.onHide();
  expect(Object.keys(p.data.follow)).toHaveLength(0);
});

it("shows used citations only, plain-text, with an explicit missing-evidence notice", async () => {
  routeGet((path) => path === "/me/personal-plans" ? mockPlanList() : path === "/me/assistant-jobs" ? { items: [readyJob()], next_offset: null } : readyJob());
  const p = page();
  await settle();
  const cardView = p.data.cards[0];
  expect(cardView.citations).toHaveLength(1);
  expect(cardView.citations[0]).toMatchObject({ chunkId: "chunk-b", source: "学校文件B", version: "3", url: "https://example.edu/b" });
  expect(JSON.stringify(cardView.citations)).not.toContain("未被使用的检索内容");
  expect(cardView.evidenceNotice).toBe("");
  // Full proposal, including unchanged dates, with 12-10 as a real change.
  expect(cardView.proposed.map((e: any) => e.date)).toEqual(["2026-12-08", "2026-12-10", "2026-12-12", "2026-12-14"]);
  const changed = cardView.changes.find((c: any) => c.date === "2026-12-10");
  expect(changed).toMatchObject({ before: "训练 · 3000 米 · 20 分钟", after: "训练 · 4000 米 · 25 分钟" });
  // Completed history is preserved, never listed as removed.
  expect(cardView.removed.map((e: any) => e.date)).not.toContain("2026-12-08");
  expect(cardView.preserved.map((e: any) => e.date)).toContain("2026-12-08");
  vi.clearAllMocks();
  const bare = readyJob({ missing_evidence: true, result: { version_id: "draft-1", citations: [], missing_evidence: true, evidence_notice: "无证据" }, citations: [{ chunk_id: "chunk-a", source_key: "A", source_url: "javascript:alert(1)", body: "x", version: "1" }] });
  routeGet((path) => path === "/me/personal-plans" ? mockPlanList() : path === "/me/assistant-jobs" ? { items: [bare], next_offset: null } : bare);
  const q = page();
  await settle();
  expect(q.data.cards[0].evidenceNotice).toContain("没有可用知识证据");
  expect(q.data.cards[0].citations).toHaveLength(0);
});

it("retries accept idempotently with the job's saved base versions and tolerates a lost response", async () => {
  routeGet((path) => path === "/me/personal-plans" ? mockPlanList([{ id: "plan-1", name: "计划", status: "active", content_version: 7, schedule_version: 12, delay_days: 0, items: [], versions: [] }]) : path === "/me/assistant-jobs" ? { items: [readyJob({ kind: "adjust" })], next_offset: null } : readyJob({ kind: "adjust" }));
  const p = page();
  await settle();
  vi.mocked(request).mockRejectedValueOnce(new Error("网络不可用，请检查本地服务。已保存的运动数据仍保留。"));
  await p.accept({ currentTarget: { dataset: { id: "job-1" } } });
  const first = posts()[0];
  expect(first[1]).toBe("/me/plan-adjustments/job-1/accept");
  // Saved job base, never the live plan counters (content 7 / schedule 12).
  expect(first[2]).toMatchObject({ expected_content_version: 4, expected_schedule_version: 9 });
  expect(p.data.error).toContain("网络不可用");
  routeGet((path) => path === "/me/personal-plans" ? mockPlanList() : path === "/me/assistant-jobs" ? { items: [], next_offset: null } : {});
  await p.accept({ currentTarget: { dataset: { id: "job-1" } } });
  const second = posts().at(-1)!;
  expect(second[1]).toBe("/me/plan-adjustments/job-1/accept");
  expect((second[2] as any).request_key).toBe((first[2] as any).request_key);
});

it("keeps accept and reject mutually exclusive while one is in flight", async () => {
  routeGet((path) => path === "/me/personal-plans" ? mockPlanList() : path === "/me/assistant-jobs" ? { items: [readyJob({ kind: "adjust" })], next_offset: null } : readyJob({ kind: "adjust" }));
  const p = page();
  await settle();
  let release: (v: any) => void = () => undefined;
  vi.mocked(request).mockImplementationOnce((() => new Promise((r) => { release = r; })) as any);
  const running = p.accept({ currentTarget: { dataset: { id: "job-1" } } });
  await settle();
  await p.reject({ currentTarget: { dataset: { id: "job-1" } } });
  const verbs = posts().map((c) => c[1]);
  expect(verbs).toEqual(["/me/plan-adjustments/job-1/accept"]);
  release({});
  await running;
});

it("on stale 409 accept refreshes plan and jobs, tells the user, and never resubmits blindly", async () => {
  routeGet((path) => path === "/me/personal-plans" ? mockPlanList() : path === "/me/assistant-jobs" ? { items: [readyJob({ kind: "adjust" })], next_offset: null } : readyJob({ kind: "adjust" }));
  const p = page();
  await settle();
  vi.mocked(request).mockImplementation((async (m: string, path: string) => {
    if (m === "POST") throw new Error("PLAN_VERSION_CONFLICT：计划内容或日程已变化");
    if (path === "/me/personal-plans") return mockPlanList();
    if (path.startsWith("/me/assistant-jobs")) return { items: [], next_offset: null };
    return {};
  }) as any);
  await p.accept({ currentTarget: { dataset: { id: "job-1" } } });
  expect(p.data.error).toContain("计划已变化");
  expect(p.data.error).toContain("已为你刷新最新计划");
  const calls = paths();
  expect(calls).toContain("/me/personal-plans?limit=50&offset=0");
  expect(calls).toContain("/me/assistant-jobs?limit=50&offset=0");
  expect(posts()).toHaveLength(1);
  expect(p.data.loading).toBe(false);
});

it("keeps the primary conflict message when the follow-up refresh also fails", async () => {
  routeGet((path) => path === "/me/personal-plans" ? mockPlanList() : path === "/me/assistant-jobs" ? { items: [readyJob({ kind: "adjust" })], next_offset: null } : readyJob({ kind: "adjust" }));
  const p = page();
  await settle();
  vi.mocked(request).mockRejectedValue(new Error("PLAN_VERSION_CONFLICT：计划内容或日程已变化"));
  await p.accept({ currentTarget: { dataset: { id: "job-1" } } });
  expect(p.data.error).toContain("计划已变化");
  expect(posts()).toHaveLength(1);
  expect(p.data.loading).toBe(false);
});

it("confirming a generate draft uses the initial confirm route with draft_version_id and saved bases", async () => {
  routeGet((path) => path === "/me/personal-plans" ? mockPlanList() : path === "/me/assistant-jobs" ? { items: [readyJob()], next_offset: null } : readyJob());
  const p = page();
  await settle();
  routeGet((path) => path === "/me/personal-plans" ? mockPlanList() : path === "/me/assistant-jobs" ? { items: [], next_offset: null } : {});
  await p.accept({ currentTarget: { dataset: { id: "job-1" } } });
  const post = posts()[0];
  expect(post[1]).toBe("/me/personal-plans/plan-1/confirm");
  expect(post[2]).toMatchObject({ draft_version_id: "draft-1", expected_content_version: 4, expected_schedule_version: 9 });
});

it("reject sends idempotent bases and never touches plan items locally", async () => {
  const plan = { id: "plan-1", name: "计划", status: "active", content_version: 4, schedule_version: 9, delay_days: 1, items: [{ id: "i1", date: "2026-12-10", kind: "train", target: null, completed_run_id: "r1" }], versions: [] };
  routeGet((path) => path === "/me/personal-plans" ? mockPlanList([plan]) : path === "/me/assistant-jobs" ? { items: [readyJob({ kind: "adjust" })], next_offset: null } : readyJob({ kind: "adjust" }));
  const p = page();
  await settle();
  const before = JSON.stringify(p.data.plans);
  routeGet((path) => path === "/me/personal-plans" ? mockPlanList([plan]) : path === "/me/assistant-jobs" ? { items: [], next_offset: null } : {});
  await p.reject({ currentTarget: { dataset: { id: "job-1" } } });
  const post = posts();
  expect(post).toHaveLength(1);
  expect(post[0][1]).toBe("/me/plan-adjustments/job-1/reject");
  expect(post[0][2]).toMatchObject({ expected_content_version: 4, expected_schedule_version: 9 });
  expect(JSON.stringify(p.data.plans)).toBe(before);
  expect(p.data.error).toBe("");
  // The reject refreshed server state rather than patching items locally.
  expect(paths()).toContain("/me/personal-plans?limit=50&offset=0");
});

it("hides the generic confirm button for AI-generated versions and for rejected source jobs", async () => {
  const plan = { id: "plan-1", name: "计划", status: "active", content_version: 4, schedule_version: 9, delay_days: 0, items: [], versions: [
    { id: "draft-1", version: 2, goal: "AI", confirmed_at: null, source: "ai_generated", based_content_version: 4, based_schedule_version: 9, items: [{ date: "2026-12-10", kind: "train", target: { distance_m: 1000 } }] },
    { id: "manual-1", version: 3, goal: "手工", confirmed_at: null, source: "manual", based_content_version: 4, based_schedule_version: 9, items: [] },
  ] };
  routeGet((path) => path === "/me/personal-plans" ? mockPlanList([plan]) : path === "/me/assistant-jobs" ? { items: [readyJob({ kind: "adjust", state: "rejected", decision: "rejected" })], next_offset: null } : readyJob({ kind: "adjust", state: "rejected", decision: "rejected" }));
  const p = page();
  await settle();
  expect(p.data.cards[0].stateLabel).toBe("已拒绝");
  expect(p.data.cards[0].actions).toBe(false);
  await p.confirm({ currentTarget: { dataset: { plan: "plan-1", version: "draft-1" } } });
  expect(posts()).toHaveLength(0);
  expect(p.data.error).toContain("AI 生成");
  const grouped = p.data.plans[0].versions[0].view;
  expect(grouped[0]).toMatchObject({ date: "2026-12-10", count: 1 });
  expect(p.data.plans[0].versions[1].view).toEqual([]);
});

it("requires an explicit plan selection when several active plans exist", async () => {
  const plans = [
    { id: "p1", name: "甲", goal: "甲目标", status: "active", content_version: 2, schedule_version: 3, delay_days: 0, items: [], versions: [{ id: "pv1", version: 2, goal: "甲版本目标", confirmed_at: "2026-12-01", based_content_version: 1, based_schedule_version: 1, items: [] }] },
    { id: "p2", name: "乙", goal: "", status: "active", content_version: 6, schedule_version: 11, delay_days: 3, items: [], versions: [{ id: "pv2", version: 6, goal: "乙版本目标", confirmed_at: "2026-12-02", based_content_version: 5, based_schedule_version: 10, items: [] }] },
  ];
  routeGet((path) => path === "/me/personal-plans" ? mockPlanList(plans) : { items: [], next_offset: null });
  const p = page({ feedback_run_id: "run-77", feeling: "hard" });
  await settle();
  expect(p.data.activePlans.map((x: any) => x.id)).toEqual(["p1", "p2"]);
  expect(p.data.selectedPlan).toBe("");
  constraintsForm(p);
  await p.adjust();
  expect(posts()).toHaveLength(0);
  expect(p.data.error).toContain("选择");
  p.pickPlan({ currentTarget: { dataset: { id: "p2" } } });
  expect(p.data.selectedPlan).toBe("p2");
  // No user goal typed: fall back to the CURRENT version's goal (backend shape:
  // no top-level plan.goal; versions carry the goal).
  p.data.goal = "";
  vi.mocked(request).mockResolvedValueOnce({ job_id: "job-adj", state: "pending", plan_id: "p2" });
  await p.adjust();
  const post = posts()[0];
  expect(post[1]).toBe("/me/personal-plans/p2/adjustments");
  expect(post[2]).toMatchObject({ expected_content_version: 6, expected_schedule_version: 11, feedback_run_id: "run-77", goal: "乙版本目标", name: "寒假计划" });
  expect((post[2] as any).constraints.max_session_duration_s).toBe(1800);
  expect((post[2] as any).request_key).toMatch(/^[0-9a-f-]{36}$/);
  // An explicit non-empty user goal wins over the version goal.
  p.data.goal = "寒假提高配速";
  vi.mocked(request).mockResolvedValueOnce({ job_id: "job-adj2", state: "pending", plan_id: "p2" });
  await p.adjust();
  expect((posts()[1][2] as any).goal).toBe("寒假提高配速");
  expect((posts()[1][2] as any).request_key).not.toBe((post[2] as any).request_key);
  await p.refreshJob("job-adj", true).catch(() => undefined);
});

it("sends feedback_run_id with the active plan's current base versions for adjustment", async () => {
  const plans = [
    { id: "old", name: "旧", status: "archived", content_version: 1, schedule_version: 1, delay_days: 0, items: [], versions: [] },
    { id: "act", name: "当前", status: "active", content_version: 6, schedule_version: 11, delay_days: 3, items: [], versions: [
      { id: "av6", version: 6, goal: "当前版本目标", confirmed_at: "2026-12-05T00:00:00Z", based_content_version: 5, based_schedule_version: 10, items: [] },
    ] },
  ];
  routeGet((path) => path === "/me/personal-plans" ? mockPlanList(plans) : { items: [], next_offset: null });
  const p = page({ feedback_run_id: "run-77", feeling: "hard" });
  await settle();
  expect(p.data.feedback).toMatchObject({ runId: "run-77", feeling: "hard", label: "较吃力" });
  expect(p.data.selectedPlan).toBe("act");
  constraintsForm(p);
  p.data.goal = "";
  p.data.startDate = "2026-12-15"; p.data.endDate = "2026-12-25"; p.data.availableDates = ["2026-12-16"]; p.data.restDates = [];
  vi.mocked(request).mockResolvedValueOnce({ job_id: "job-adj", state: "pending", plan_id: "act" });
  await p.adjust();
  const post = posts()[0];
  expect(post[1]).toBe("/me/personal-plans/act/adjustments");
  expect(post[2]).toMatchObject({ expected_content_version: 6, expected_schedule_version: 11, feedback_run_id: "run-77", goal: "当前版本目标" });
  await p.refreshJob("job-adj", true).catch(() => undefined);
});

it("discards cross-account cached job ids and does not resume them", async () => {
  storage["schedule:jobs:v1"] = "job-from-other-account";
  storage["schedule:jobs:v1:user"] = "student-b";
  routeGet((path) => path === "/me/personal-plans" ? mockPlanList() : { items: [], next_offset: null });
  const p = page();
  await settle();
  expect(p.data.focusJob).toBe("");
});

it("keeps the existing plan view and records when a network failure occurs", async () => {
  const plan = { id: "plan-1", name: "计划", status: "active", content_version: 4, schedule_version: 9, delay_days: 2, items: [], versions: [] };
  routeGet((path) => path === "/me/personal-plans" ? mockPlanList([plan]) : { items: [], next_offset: null });
  const p = page();
  await settle();
  routeGet(() => { throw new Error("网络不可用，请检查本地服务。已保存的运动数据仍保留。"); });
  const refresh = p.refreshAll();
  await expect(refresh).rejects.toThrow("网络不可用");
  await p.refreshJobs();
  await settle();
  expect(p.data.plans).toHaveLength(1);
  expect(p.data.plans[0].delay_days).toBe(2);
});

it("clears pending timers on onHide", async () => {
  vi.useFakeTimers();
  routeGet((path) => path === "/me/personal-plans" ? mockPlanList() : { items: [{ id: "j1", kind: "generate", state: "pending", decision: "pending", plan_id: null, draft_version_id: null, created_at: "2026-12-09T01:00:00Z" }], next_offset: null });
  const p = page();
  await vi.advanceTimersByTimeAsync(0);
  expect(Object.keys(p.data.follow)).toContain("j1");
  p.onHide();
  expect(Object.keys(p.data.follow)).toHaveLength(0);
  vi.useRealTimers();
});

const validRun = (over: Record<string, any> = {}) => ({ id: "run-1", state: "completed", mode: "free", validity: { status: "valid", reasons: [] }, statistics: { effective_distance_m: 1000, recorded_distance_m: 1000, moving_s: 600, elapsed_s: 620, average_pace_s_per_km: 600, splits: [], quality_flags: [], lap_count: null, calories_kcal: null }, decision: null, snapshot: {}, ...over });

it("result page shows feedback for valid completed records in core mode without calling /analysis", async () => {
  vi.mocked(features).mockResolvedValue({ plans: false, assistant: false, fortune: false, pet: false, school_header: false, plan_generation: true, run_feedback: true });
  routeGet(() => validRun());
  const r = resultPage("run-1");
  await settle();
  expect(r.data.canFeedback).toBe(true);
  expect(r.data.canAdjust).toBe(true);
  // Nothing persisted yet: the adjust action is not offered.
  r.adjustPlan();
  expect(navigated).toHaveLength(0);
  vi.mocked(request).mockResolvedValueOnce({});
  await r.feeling({ currentTarget: { dataset: { value: "moderate" } } });
  const calls = paths();
  expect(calls).toContain("/runs/run-1/feedback");
  expect(calls.some((p) => p.includes("/analysis"))).toBe(false);
  expect(posts().find((c) => c[1] === "/runs/run-1/feedback")![2]).toEqual({ feeling: "moderate" });
  r.adjustPlan();
  expect(navigated[0]).toBe("/pages/schedule/index?feedback_run_id=run-1&feeling=moderate");
});

it("invalid, unfinished, replay or unconfirmed records never render feedback and never call it", async () => {
  vi.mocked(features).mockResolvedValue({ plans: false, assistant: true, fortune: false, pet: false, school_header: false, plan_generation: true, run_feedback: true });
  routeGet(() => validRun({ id: "run-2", state: "completed", validity: { status: "invalid", reasons: ["distance_short"] }, statistics: null }));
  const r = resultPage("run-2");
  await settle();
  expect(r.data.canFeedback).toBe(false);
  expect(r.data.canAdjust).toBe(false);
  await r.feeling({ currentTarget: { dataset: { value: "easy" } } });
  r.adjustPlan();
  expect(paths().some((p) => p.includes("feedback"))).toBe(false);
  expect(navigated).toHaveLength(0);
  // Unfinished record.
  routeGet(() => validRun({ id: "run-u", state: "running" }));
  r.setData({ id: "run-u" });
  await r.load();
  expect(r.data.canFeedback).toBe(false);
  // Replay/synthetic record: effective for display but never for feedback/AI.
  routeGet(() => validRun({ id: "run-replay", snapshot: { recording_source: "replay" } }));
  r.setData({ id: "run-replay" });
  await r.load();
  expect(r.data.canFeedback).toBe(false);
  expect(r.data.canAdjust).toBe(false);
  // Flag off => controls hidden (fail closed) even for a valid record.
  vi.mocked(features).mockResolvedValue({ plans: false, assistant: false, fortune: false, pet: false, school_header: false, plan_generation: false, run_feedback: false });
  routeGet(() => validRun({ id: "run-3" }));
  r.setData({ id: "run-3" });
  await r.load();
  expect(r.data.canFeedback).toBe(false);
  expect(r.data.canAdjust).toBe(false);
  expect(paths().some((p) => p.includes("/analysis"))).toBe(false);
});

it("restores legacy analysis-status load only for the assistant flag", async () => {
  vi.mocked(features).mockResolvedValue({ plans: false, assistant: true, fortune: false, pet: false, school_header: false, plan_generation: false, run_feedback: false });
  routeGet((path) => path.includes("/analysis") ? { state: "ready", input_hash: "h", result: null } : validRun({ id: "run-legacy" }));
  const r = resultPage("run-legacy");
  await settle();
  expect(paths()).toContain("/runs/run-legacy/analysis");
  vi.clearAllMocks();
  vi.mocked(features).mockResolvedValue({ plans: false, assistant: false, fortune: false, pet: false, school_header: false, plan_generation: true, run_feedback: true });
  routeGet(() => validRun({ id: "run-core" }));
  const c = resultPage("run-core");
  await settle();
  expect(paths().some((p) => p.includes("/analysis"))).toBe(false);
  await c.analysisStatus();
  await c.analyze();
  expect(paths().some((p) => p.includes("/analysis"))).toBe(false);
});

it("feedback failure keeps the record readable, unlocks the buttons and never offers stale adjust", async () => {
  vi.mocked(features).mockResolvedValue({ plans: false, assistant: false, fortune: false, pet: false, school_header: false, plan_generation: true, run_feedback: true });
  routeGet(() => validRun({ id: "run-f" }));
  const r = resultPage("run-f");
  await settle();
  vi.mocked(request).mockRejectedValueOnce(new Error("MODEL_TIMEOUT"));
  await r.feeling({ currentTarget: { dataset: { value: "hard" } } });
  expect(r.data.error).toContain("感受未保存");
  expect(r.data.feelingSaving).toBe(false);
  expect(r.data.feeling).toBe("");
  expect(r.data.run.id).toBe("run-f");
  r.adjustPlan();
  expect(navigated).toHaveLength(0);
});

afterEach(() => { stopAll(); vi.useRealTimers(); });
