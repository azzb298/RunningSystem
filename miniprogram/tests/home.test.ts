import { beginRun } from "../src/services/runtime";
import { features } from "../src/services/features";
import { beforeAll, beforeEach, afterAll, describe, expect, it, vi } from "vitest";
import { cachedCatalog, request, toast } from "../src/services/api";

vi.mock("../src/services/api", () => ({
  request: vi.fn(), cachedCatalog: vi.fn(), login: vi.fn(),
  session: vi.fn(() => ({ subject_id: "test-user" })),
  message: (e: Error) => e.message, toast: vi.fn(),
}));
vi.mock("../src/services/features", () => ({ features: vi.fn(), BASE_FEATURES: { plans: true, assistant: true, fortune: true, pet: false, school_header: false } }));
// Focused S10 core daily-fortune regressions live in daily-fortune.test.ts; the
// shared api/features/runtime mocks above are intentionally reused by that file.
vi.mock("../src/services/runtime", () => ({
  beginRun: vi.fn(), current: vi.fn(), clearFinished: vi.fn(),
}));
let definition: any;
const storage = new Map<string, unknown>();
const wxMock = {
  getStorageSync: vi.fn((key: string) => storage.get(key)),
  setStorageSync: vi.fn((key: string, value: unknown) => storage.set(key, value)),
  showModal: vi.fn(), navigateTo: vi.fn(),
};
beforeAll(async () => {
  vi.stubGlobal("Page", (value: unknown) => { definition = value; });
  vi.stubGlobal("wx", wxMock);
  await import("../src/pages/home/index");
});
afterAll(() => vi.unstubAllGlobals());
beforeEach(() => { vi.clearAllMocks(); storage.clear(); vi.mocked(features).mockResolvedValue({ plans: true, assistant: true, fortune: true, pet: false, school_header: false }); });
function page() {
  return {
    ...definition,
    data: JSON.parse(JSON.stringify(definition.data)),
    setData(values: Record<string, unknown>) { Object.assign(this.data, values); },
  };
}
const selectMode = (index: number) => ({ currentTarget: { dataset: { index } } });

describe("segmented homepage interactions", () => {
  it("resets stale saved campus mode to free and does not request future modules", async () => {
    storage.set("selection:v2", { mode: "campus", planId: "old" });
    vi.mocked(features).mockResolvedValueOnce({ plans: false, assistant: false, fortune: false, pet: false, school_header: false });
    vi.mocked(cachedCatalog).mockResolvedValueOnce({ value: { items: [] }, offline: false });
    const p = page();
    await p.load();
    expect(p.data.mode).toBe("free");
    expect(p.data.modes).toEqual(["自由跑"]);
    expect(request).not.toHaveBeenCalled();
    await p.modeChange(selectMode(2));
    expect(p.data.mode).toBe("free");
  });

  it("switches the campus/custom/free segments without retaining another mode's plan", async () => {
    const p = page();
    vi.mocked(cachedCatalog).mockResolvedValueOnce({ value: { items: [{ id: "campus", name: "校园任务", latest_version: { id: "v1", version: 1, rules: { min_distance_m: 1000, min_laps: 2 } } }] }, offline: false });
    await p.modeChange(selectMode(2));
    expect(p.data.mode).toBe("campus");
    expect(p.data.planNames).toEqual(["校园任务 · v1"]);
    expect(storage.get("selection:v2")).toMatchObject({ mode: "campus", planId: "campus" });
    vi.mocked(cachedCatalog).mockResolvedValueOnce({ value: { items: [] }, offline: false });
    await p.modeChange(selectMode(1));
    expect(p.data.mode).toBe("custom");
    expect(p.data.plans).toEqual([]);
    expect(p.data.summary).toBe("请先创建自定计划");
    expect(storage.get("selection:v2")).toMatchObject({ mode: "custom", planId: undefined });
    await p.modeChange(selectMode(0));
    expect(p.data.mode).toBe("free");
    expect(p.data.loading).toBe(false);
  });
  it("blocks overlapping segment loads and never reuses a stale plan after a failed load", async () => {
    const p = page();
    p.data.loading = true;
    await p.modeChange(selectMode(2));
    expect(cachedCatalog).not.toHaveBeenCalled();
    p.data.loading = false;
    p.data.plans = [{ id: "old", name: "旧计划" }];
    vi.mocked(cachedCatalog).mockRejectedValueOnce(new Error("offline"));
    await p.modeChange(selectMode(1));
    expect(p.data.plans).toEqual([]);
    expect(p.data.planNames[0]).toContain("加载失败");
    expect(p.data.loading).toBe(false);
    expect(toast).toHaveBeenCalled();
  });
  it("keeps the selected venue ID intact while simplifying its display name and status", async () => {
    storage.set("selection:v2", { venueId: "demo" });
    vi.mocked(cachedCatalog).mockResolvedValueOnce({ value: { items: [{ id: "demo", name: "DEMO 虚构操场（非真实开放信息）", opening_status: "open", is_demo: true, notices: [] }] }, offline: false });
    vi.mocked(request).mockResolvedValueOnce({ result: null }).mockResolvedValueOnce({ active_sample_count: 0, sample_status: "no_samples", as_of: "2026-11-27T10:00:00Z" });
    const p = page();
    await p.load();
    expect(p.data.venueIndex).toBe(1);
    expect(p.data.venues[0]).toMatchObject({ id: "demo", name: "DEMO 虚构操场（非真实开放信息）", display_name: "虚构操场", display_status: "开放", is_demo: true });
    expect(p.data.heat).toContain("无法判断拥挤程度");
    expect(storage.get("selection:v2")).toMatchObject({ venueId: "demo" });
  });
  it("does not overwrite the new venue's sample information with a late response", async () => {
    let resolveOld!: (value: unknown) => void;
    vi.mocked(request).mockImplementationOnce(() => new Promise((resolve) => { resolveOld = resolve; }));
    const p = page();
    p.data.venues = [{ id: "old" }, { id: "new" }];
    p.data.venueIndex = 1;
    const oldRequest = p.refreshHeat();
    p.data.venueIndex = 2;
    vi.mocked(request).mockResolvedValueOnce({ active_sample_count: 4, sample_status: "available", as_of: "2026-11-27T10:01:00Z" });
    await p.refreshHeat();
    resolveOld({ active_sample_count: 0, sample_status: "no_samples", as_of: "2026-11-27T10:00:00Z" });
    await oldRequest;
    expect(p.data.heat).toContain("4 人");
    expect(p.data.heat).toContain("不代表操场总人数");
  });
  it("opens the real daily fortune and reuses it on a second tap", async () => {
    vi.mocked(request).mockResolvedValueOnce({ result: { recommendation: { headline: "今天，按自己的节奏跑。" } } });
    const p = page();
    await p.fortune();
    await p.fortune();
    expect(request).toHaveBeenCalledTimes(1);
    expect(request).toHaveBeenCalledWith("POST", "/fortune/draw");
    expect(wxMock.showModal).toHaveBeenCalledTimes(2);
    expect(wxMock.showModal).toHaveBeenLastCalledWith(expect.objectContaining({ title: "每日跑签", content: expect.stringContaining("今天，按自己的节奏跑。"), showCancel: false }));
    expect(p.data.fortuneLoading).toBe(false);
  });
});

it("offers remote recovery when this device has no matching local session", async () => {
  vi.mocked(request).mockResolvedValueOnce({ run: { id: "remote", client_uuid: "old-device", state: "running" } });
  const p = page();
  await p.checkRemote();
  expect(p.data.remoteActive.id).toBe("remote");
  await p.startWith(false);
  expect(p.data.error).toContain("未完成记录");
  expect(wxMock.showModal).not.toHaveBeenCalled();
});


it("keeps pet capability independent of venue catalog failures", async () => {
  vi.mocked(features).mockResolvedValueOnce({ plans: false, assistant: false, fortune: false, pet: true, school_header: false });
  vi.mocked(cachedCatalog).mockRejectedValueOnce(new Error("catalog offline"));
  const p = page(); await p.load();
  expect(p.data.features.pet).toBe(true);
  expect(p.data.petRefreshKey).toBe(1);
  expect(p.data.error).toBe("catalog offline");
});

it("core custom uses today's item and campus keeps both associations", async () => {
  const p = page(); p.data.features.personal_plans = true;
  const item = { id: "item", personal_plan_item_id: "item", name: "今日", schedule_version: 7, target: { distance_m: 100 } };
  vi.mocked(cachedCatalog).mockResolvedValueOnce({ value: { items: [item] }, offline: false });
  await p.modeChange(selectMode(1));
  expect(cachedCatalog).toHaveBeenCalledWith("/me/personal-plan-items?limit=100");
  wxMock.showModal.mockImplementation((o: any) => o.success({ confirm: true }));
  await p.startWith(false);
  expect(beginRun).toHaveBeenLastCalledWith(expect.objectContaining({ personal_plan_item_id: "item", personal_schedule_version: 7, user_plan_id: undefined, cached_target: undefined }), item.target, undefined);
  vi.mocked(cachedCatalog).mockResolvedValueOnce({ value: { items: [{ id: "task", name: "校园", latest_version: { id: "version", rules: { min_distance_m: 100 } } }] }, offline: false });
  vi.mocked(request).mockResolvedValueOnce({ items: [item] });
  await p.modeChange(selectMode(2)); p.data.personalIndex = 1;
  await p.startWith(false);
  expect(beginRun).toHaveBeenLastCalledWith(expect.objectContaining({ plan_version_id: "version", personal_plan_item_id: "item", personal_schedule_version: 7 }), expect.anything(), undefined);
  await p.modeChange(selectMode(0)); await p.startWith(false);
  expect(beginRun).toHaveBeenLastCalledWith(expect.objectContaining({ personal_plan_item_id: undefined }), expect.anything(), undefined);
});
