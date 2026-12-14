import { features } from "../src/services/features";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { cachedCatalog, request, session } from "../src/services/api";

const feed = (over: Record<string, unknown> = {}) => ({
  status: "available", source: "weather-api", observed_at: "2026-03-04T23:30:00Z",
  expires_at: "2026-03-05T02:00:00Z", text: "多云 18℃", ...over,
});
const payload = (over: Record<string, unknown> = {}) => ({
  business_date: "2026-03-05",
  as_of: "2026-03-05T00:10:00Z",
  weather: feed(),
  air_quality: feed({ source: "aqi-api", text: "空气良 AQI 62" }),
  venue: { status: "available", as_of: "2026-03-05T00:05:00Z", name: "东操场", opening_status: "open", is_demo: false },
  goals: { status: "available", as_of: "2026-03-05T00:00:00Z", items: [{ name: "今日耐力", target: { distance_m: 3000, min_pace_s_per_km: 330, max_pace_s_per_km: 400 } }] },
  advice: { status: "available", as_of: "2026-03-05T00:10:00Z", text: "今天适合轻松跑。" },
  ...over,
});
const HEAT = { active_sample_count: 0, sample_status: "no_samples", as_of: "2026-03-05T00:00:00Z" };
const DOMAIN = { id: "dom", name: "东操场", opening_status: "open", is_demo: false, notices: [] };

vi.mock("../src/services/api", () => ({
  request: vi.fn(), cachedCatalog: vi.fn(), login: vi.fn(),
  session: vi.fn(() => ({ subject_id: "test-user" })),
  message: (e: Error) => e.message, toast: vi.fn(),
}));
vi.mock("../src/services/features", () => ({
  features: vi.fn(),
  BASE_FEATURES: { plans: true, assistant: false, fortune: false, pet: false, school_header: false, daily_fortune: false },
}));
vi.mock("../src/services/runtime", () => ({ beginRun: vi.fn(), current: vi.fn(), clearFinished: vi.fn() }));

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
beforeEach(() => {
  vi.clearAllMocks();
  storage.clear();
  vi.mocked(request).mockReset();
  vi.mocked(cachedCatalog).mockReset();
  vi.spyOn(Date, "now").mockReturnValue(Date.parse("2026-03-05T00:10:00Z"));
  vi.mocked(session).mockReturnValue({ subject_id: "test-user", access_token: "t", expires_at: "2099-01-01T00:00:00Z", mock: false } as any);
  vi.mocked(cachedCatalog).mockResolvedValue({ value: { items: [] }, offline: false } as any);
  vi.mocked(features).mockResolvedValue({ plans: true, assistant: false, fortune: false, pet: false, school_header: false, daily_fortune: true } as any);
});
function page() {
  const data = JSON.parse(JSON.stringify(definition.data));
  data.features = { ...(data.features || {}), daily_fortune: true };
  return {
    ...definition,
    data,
    setData(values: Record<string, unknown>) { Object.assign(this.data, values); },
  };
}

describe("S10 core daily fortune panel", () => {
  it("shows weather, source, timestamp, goals and advice after a successful home load", async () => {
    storage.set("selection:v2", { venueId: "dom" } as any);
    vi.mocked(cachedCatalog).mockResolvedValueOnce({ value: { items: [DOMAIN] }, offline: false } as any);
    vi.mocked(request).mockImplementation(async (_m: string, path: string) => {
      if (path === "/venues/dom/heat") return HEAT as any;
      if (path === "/me/daily-fortune?venue_id=dom") return payload() as any;
      throw new Error("unexpected " + path);
    });
    const p = page();
    await p.load();
    expect(p.data.dailyFortune.weatherLine).toBe("多云 18℃");
    expect(p.data.dailyFortune.weatherSource).toBe("weather-api");
    // Asia/Shanghai: 23:30Z -> 03-05 07:30
    expect(p.data.dailyFortune.weatherTime).toBe("03-05 07:30");
    expect(p.data.dailyFortune.airLine).toContain("空气良");
    expect(p.data.dailyFortune.goalLines[0]).toContain("3 公里");
    expect(p.data.dailyFortune.goalLines[0]).toContain("配速 330～400");
    expect(p.data.dailyFortune.adviceLine).toBe("今天适合轻松跑。");
    expect(p.data.dailyFortune.venueLine).toContain("东操场");
    expect(p.data.dailyFortuneLoading).toBe(false);
    const paths = vi.mocked(request).mock.calls.map((c) => String(c[1]));
    expect(paths.filter((x) => x.indexOf("/me/daily-fortune") === 0)).toHaveLength(1);
    expect(paths.some((x) => x.indexOf("/fortune/") === 0 || x.indexOf("/assistant/") === 0)).toBe(false);
  });

  it("keeps missing and expired feeds independent of venue, goals and advice", async () => {
    vi.mocked(request).mockResolvedValueOnce(payload({
      weather: feed({ status: "expired", text: "旧天气文本" }),
      air_quality: feed({ status: "unavailable", source: null, observed_at: null, expires_at: null, text: null }),
    }) as any);
    const p = page();
    await p.loadDailyFortune();
    expect(p.data.dailyFortune.weatherState).toBe("stale");
    expect(p.data.dailyFortune.weatherLine).toBe("天气信息已过期，暂无最新数据。");
    expect(p.data.dailyFortune.weatherLine).not.toContain("旧天气文本");
    expect(p.data.dailyFortune.airLine).toBe("空气质量暂不可用。");
    expect(p.data.dailyFortune.venueLine).toContain("东操场");
    expect(p.data.dailyFortune.goalLines).toHaveLength(1);
    expect(p.data.dailyFortune.adviceLine).toBe("今天适合轻松跑。");
  });

  it("labels demo venues and falls back when there are no goals", async () => {
    vi.mocked(request).mockResolvedValueOnce(payload({
      venue: { status: "available", as_of: "2026-03-05T00:05:00Z", name: "虚构操场", opening_status: "closed", is_demo: true },
      goals: { status: "unavailable", as_of: null, items: [] },
    }) as any);
    const p = page();
    await p.loadDailyFortune();
    expect(p.data.dailyFortune.venueLine).toContain("DEMO");
    expect(p.data.dailyFortune.venueLine).toContain("已关闭");
    expect(p.data.dailyFortune.goalLines).toEqual([]);
    expect(p.data.dailyFortune.goalState).toBe("missing");
    expect(p.data.dailyFortune.adviceLine).toBe("今天适合轻松跑。");
  });

  it("stays nonblocking while the fortune request hangs, then shows a separate failure and retries", async () => {
    let release!: (value: unknown) => void;
    vi.mocked(cachedCatalog).mockResolvedValueOnce({ value: { items: [DOMAIN] }, offline: false } as any);
    vi.mocked(request).mockImplementation((_m: string, path: string) => {
      if (path === "/venues/dom/heat") return Promise.resolve(HEAT) as any;
      if (path.indexOf("/me/daily-fortune") === 0) return new Promise((resolve) => { release = resolve; }) as any;
      return Promise.reject(new Error("unexpected " + path)) as any;
    });
    const p = page();
    await p.load();
    expect(p.data.loading).toBe(false);
    expect(p.data.dailyFortuneLoading).toBe(true);
    // An explicit refresh is fire-and-forget and never awaits the hung request.
    expect(p.dailyFortuneRefresh()).toBeUndefined();
    expect(p.data.dailyFortuneLoading).toBe(true);
    release(payload());
    await Promise.resolve();
    await Promise.resolve();
    expect(p.data.dailyFortune.weatherLine).toBe("多云 18℃");

    vi.mocked(request).mockRejectedValueOnce(new Error("跑签服务暂不可用"));
    await p.loadDailyFortune();
    expect(p.data.dailyFortuneError).toBe("跑签服务暂不可用");
    expect(p.data.error).toBe("");
    expect(p.data.dailyFortune.date).toBe("");
    expect(p.data.dailyFortuneLoading).toBe(false);

    vi.mocked(request).mockResolvedValueOnce(payload() as any);
    expect(p.dailyFortuneRetry()).toBeUndefined();
    await Promise.resolve();
    await Promise.resolve();
    expect(p.data.dailyFortuneError).toBe("");
    expect(p.data.dailyFortune.adviceLine).toBe("今天适合轻松跑。");
  });

  it("refreshes the fortune when the selected venue changes", async () => {
    vi.mocked(cachedCatalog).mockResolvedValueOnce({ value: { items: [DOMAIN] }, offline: false } as any);
    vi.mocked(request).mockImplementation(async (_m: string, path: string) => {
      if (path === "/venues/dom/heat") return HEAT as any;
      if (path === "/me/daily-fortune?venue_id=dom") {
        return payload({ venue: { status: "available", as_of: null, name: "换过的场地", opening_status: "open", is_demo: false } }) as any;
      }
      if (path === "/me/daily-fortune") return payload() as any;
      throw new Error("unexpected " + path);
    });
    const p = page();
    await p.load();
    vi.mocked(cachedCatalog).mockResolvedValueOnce({ value: { items: [] }, offline: false } as any);
    await p.venueChange({ detail: { value: 0 } } as any);
    await Promise.resolve();
    await Promise.resolve();
    expect(vi.mocked(request).mock.calls.map((c) => String(c[1]))).toContain("/me/daily-fortune");
  });

  it("discards out-of-order venue responses", async () => {
    let releaseOld!: (value: unknown) => void;
    const p = page();
    p.data.venues = [{ id: "old" }, { id: "new" }];
    p.data.venueIndex = 1;
    vi.mocked(request).mockImplementationOnce(() => new Promise((resolve) => { releaseOld = resolve; }) as any);
    const oldRequest = p.loadDailyFortune();
    p.data.venueIndex = 2;
    vi.mocked(request).mockResolvedValueOnce(payload({
      venue: { status: "available", as_of: null, name: "新操场", opening_status: "open", is_demo: false },
    }) as any);
    await p.loadDailyFortune();
    expect(p.data.dailyFortune.venueLine).toContain("新操场");
    releaseOld(payload({ venue: { status: "available", as_of: null, name: "旧操场", opening_status: "open", is_demo: false } }));
    await oldRequest;
    expect(p.data.dailyFortune.venueLine).toContain("新操场");
    expect(p.data.dailyFortune.venueLine).not.toContain("旧操场");

    vi.mocked(request).mockResolvedValueOnce(payload({
      venue: { status: "available", as_of: null, name: "换过的场地", opening_status: "open", is_demo: false },
    }) as any);
    vi.mocked(request).mockResolvedValueOnce(HEAT as any);
    await p.venueChange({ detail: { value: 1 } } as any);
    await Promise.resolve();
    expect(vi.mocked(request).mock.calls.some((c) => c[1] === "/me/daily-fortune?venue_id=new")).toBe(true);
    expect(p.data.dailyFortune.venueLine).toContain("换过的场地");
  });

  it("discards a late response after a user switch and clears stale state on hide", async () => {
    let release!: (value: unknown) => void;
    const p = page();
    vi.mocked(request).mockImplementationOnce(() => new Promise((resolve) => { release = resolve; }) as any);
    const pending = p.loadDailyFortune();
    vi.mocked(session).mockReturnValue({ subject_id: "other-user", access_token: "t2", expires_at: "2099-01-01T00:00:00Z", mock: false } as any);
    vi.mocked(request).mockResolvedValueOnce(payload({ advice: { status: "available", as_of: null, text: "另一个用户的跑签" } }) as any);
    await p.loadDailyFortune();
    expect(p.data.dailyFortune.adviceLine).toBe("另一个用户的跑签");
    release(payload({ advice: { status: "available", as_of: null, text: "上一个用户的跑签" } }));
    await pending;
    expect(p.data.dailyFortune.adviceLine).toBe("另一个用户的跑签");

    p.onHide();
    expect(p.data.dailyFortune.date).toBe("");
    expect(p.data.dailyFortune.adviceLine).toBe("");
    expect(p.data.dailyFortuneLoading).toBe(false);
  });

  it("never shows an old payload as fresh when the panel is reopened", async () => {
    vi.mocked(request).mockResolvedValueOnce(payload() as any).mockResolvedValueOnce(payload({
      weather: feed({ status: "expired", text: "旧天气文本" }),
      advice: { status: "available", as_of: null, text: "重新获取的建议" },
    }) as any);
    const p = page();
    await p.loadDailyFortune();
    expect(p.data.dailyFortune.weatherLine).toBe("多云 18℃");
    p.dailyFortuneClose();
    expect(p.data.dailyFortuneOpen).toBe(false);
    p.dailyFortuneToggle();
    expect(p.data.dailyFortuneOpen).toBe(true);
    expect(p.data.dailyFortune.weatherLine).toBe("");
    expect(p.data.dailyFortune.weatherLine).not.toContain("旧天气文本");
    expect(p.data.dailyFortune.date).toBe("");
    await Promise.resolve();
    await Promise.resolve();
    expect(p.data.dailyFortune.weatherLine).toBe("天气信息已过期，暂无最新数据。");
    expect(p.data.dailyFortune.adviceLine).toBe("重新获取的建议");
    p.dailyFortuneToggle();
    expect(p.data.dailyFortuneOpen).toBe(false);
  });

  it("keeps the legacy fortune gate separate and skips the request when off or logged out", async () => {
    vi.mocked(request).mockRejectedValue(new Error("should not be called"));
    const legacy = page();
    legacy.data.features.fortune = true;
    legacy.data.features.daily_fortune = false;
    expect(legacy.dailyFortuneToggle()).toBeUndefined();
    await Promise.resolve();
    expect(request).not.toHaveBeenCalled();
    expect(legacy.data.dailyFortune.date).toBe("");

    vi.mocked(session).mockReturnValue(undefined as any);
    const loggedOut = page();
    loggedOut.data.features.daily_fortune = true;
    await loggedOut.loadDailyFortune();
    expect(request).not.toHaveBeenCalled();
    expect(loggedOut.data.dailyFortuneLoading).toBe(false);

    vi.mocked(session).mockReturnValue({ subject_id: "test-user", access_token: "t", expires_at: "2099-01-01T00:00:00Z", mock: false } as any);
    vi.mocked(request).mockReset();
    vi.mocked(request).mockResolvedValue(payload() as any);
    const on = page();
    on.data.features.daily_fortune = true;
    await on.loadDailyFortune();
    expect(request).toHaveBeenCalledWith("GET", "/me/daily-fortune");
  });
});
