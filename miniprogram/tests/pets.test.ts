import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { session } from "../src/services/api";
import { getPetState, getPetEvents, getPetCollection, petView } from "../src/services/pets";
vi.mock("../src/services/api", () => ({ request: vi.fn(), session: vi.fn(), message: (e: Error) => e.message }));
vi.mock("../src/services/pets", async importOriginal => ({ ...await importOriginal<typeof import("../src/services/pets")>(), getPetState: vi.fn(), getPetEvents: vi.fn(), getPetCollection: vi.fn() }));
let definition: any;
const storage = new Map<string, unknown>();
const wxMock = { hideTabBar: vi.fn(), showTabBar: vi.fn(), getStorageSync: vi.fn((k: string) => storage.get(k)), setStorageSync: vi.fn((k: string, v: unknown) => storage.set(k, v)) };
const response = (stage = "youth", id = "pet-a") => ({ prototype: true, as_of: "2026-12-07T00:00:00Z", current: { id, stage, energy: 10, energy_target: 50, progress: .2, stage_started_at: "2026-12-04T00:00:00Z", deadline_at: "2026-12-11T00:00:00Z", expires_at: "2026-12-14T00:00:00Z", earliest_transition_at: "2026-12-07T00:00:00Z", archived_at: null, rules: { prototype: true, version: "v1" } } });
beforeAll(async () => {
  vi.stubGlobal("Component", (d: unknown) => { definition = d; }); vi.stubGlobal("wx", wxMock);
  await import("../src/components/pet-companion/index");
});
afterAll(() => vi.unstubAllGlobals());
beforeEach(() => {
  vi.clearAllMocks(); storage.clear();
  vi.mocked(session).mockReturnValue({ subject_id: "user-a" } as any);
  vi.mocked(getPetState).mockResolvedValue(response() as any);
  vi.mocked(getPetEvents).mockResolvedValue({ items: [], next_offset: null });
  vi.mocked(getPetCollection).mockResolvedValue({ items: [], next_offset: null });
});
function component() {
  return { ...definition.methods, properties: { enabled: true }, data: structuredClone(definition.data), triggerEvent: vi.fn(), setData(values: Record<string, unknown>) { Object.assign(this.data, values); } };
}
describe("homepage pet companion", () => {
  it("loads real stage and energy without requiring a pet to exist", async () => {
    const p = component(); await p.refresh();
    expect(p.data.view).toMatchObject({ title: "青年期", percent: 20, image: "/assets/pets/youth.png" });
    vi.mocked(getPetState).mockResolvedValueOnce({ prototype: true, as_of: response().as_of, current: null });
    await p.refresh(); expect(p.data.pet).toBeNull(); expect(p.data.view.subtitle).toContain("有机会获得鸡蛋");
  });
  it("does not disguise a failed state request as pet expiration", async () => {
    const p = component(); await p.refresh();
    vi.mocked(getPetState).mockRejectedValueOnce(new Error("网络不可用")); await p.refresh();
    expect(p.data.error).toBe("网络不可用"); expect(p.data.pet.id).toBe("pet-a");
    expect(p.data.loading).toBe(false);
  });
  it("ignores late state responses after another refresh or account change", async () => {
    const p = component(); let resolve!: (v: any) => void;
    vi.mocked(getPetState).mockImplementationOnce(() => new Promise(r => { resolve = r; }));
    const old = p.refresh(); await p.refresh(); resolve(response("adult", "old")); await old;
    expect(p.data.pet.id).toBe("pet-a");
    vi.mocked(getPetState).mockImplementationOnce(() => new Promise(r => { resolve = r; }));
    const stale = p.refresh(); vi.mocked(session).mockReturnValue({ subject_id: "user-b" } as any); resolve(response()); await stale;
    expect(p.data.loading).toBe(false); expect(p.data.pet).toBeNull(); // stale account data is cleared immediately
    await p.refresh(); expect(p.data.owner).toBe("user-b");
  });
  it("blocks stale data on logout and asks login when opening", async () => {
    const p = component(); await p.refresh(); vi.mocked(session).mockReturnValue(undefined);
    await p.refresh(); expect(p.data.pet).toBeNull(); expect(p.data.collection).toEqual([]);
    p.open(); expect(p.triggerEvent).toHaveBeenCalledWith("signin"); expect(p.data.sheetOpen).toBe(false);
  });
  it("opens from home, hides native tabs, and restores them on leaving", async () => {
    const p = component(); p.open(); await Promise.resolve();
    expect(p.data.sheetOpen).toBe(true); expect(wxMock.hideTabBar).toHaveBeenCalled();
    expect(p.triggerEvent).toHaveBeenCalledWith("overlaychange", { open: true });
    definition.pageLifetimes.hide.call(p);
    expect(p.data.sheetOpen).toBe(false); expect(wxMock.showTabBar).toHaveBeenCalled();
    expect(p.data.pet).toBeNull();
    // A late native hide callback cannot hide the restored tab bar.
    wxMock.hideTabBar.mock.calls[0][0].success(); expect(wxMock.showTabBar).toHaveBeenCalledTimes(2);
  });
  it("shows collection inside the panel and retries the same failed page", async () => {
    const p = component(); await p.refresh(); p.setData({ sheetOpen: true });
    vi.mocked(getPetCollection).mockResolvedValueOnce({ items: [{ ...response().current, stage: "archived", archived_at: response().as_of }], next_offset: 20 } as any);
    await p.showCollection(); expect(p.data.tab).toBe("collection"); expect(p.data.collection.length).toBe(1);
    vi.mocked(getPetCollection).mockRejectedValueOnce(new Error("offline")); await p.moreCollection();
    expect(p.data.collection.length).toBe(1); expect(p.data.nextOffset).toBe(20);
    await p.retryCollection(); expect(getPetCollection).toHaveBeenLastCalledWith(20);
    p.backToPet(); expect(p.data.tab).toBe("pet");
  });
  it("ignores a collection response after closing the panel", async () => {
    const p = component(); await p.refresh(); p.setData({ sheetOpen: true });
    let resolve!: (v: any) => void;
    vi.mocked(getPetCollection).mockImplementationOnce(() => new Promise(r => { resolve = r; }));
    const pending = p.showCollection(); p.close(); resolve({ items: [response().current], next_offset: null }); await pending;
    expect(p.data.collection).toEqual([]);
  });
  it("deduplicates event notices per account without blocking state on events error", async () => {
    vi.mocked(getPetEvents).mockResolvedValue({ items: [{ id: "event1", kind: "energy", payload: { amount: 2 } }] } as any);
    const p = component(); await p.refresh(); expect(p.data.notice).toContain("2 能量");
    p.reset(); await p.refresh(); expect(p.data.notice).toBe("");
    vi.mocked(getPetEvents).mockRejectedValueOnce(new Error("events offline")); await p.refresh();
    expect(p.data.pet.id).toBe("pet-a"); expect(p.data.error).toBe("");
  });
  it("expresses grace and caps progress without displaying fake grown stages", () => {
    const pet = { ...response().current, in_grace: true, progress: 2 } as any;
    expect(petView(pet, response().as_of)).toMatchObject({ percent: 100, warning: true, stage: "youth" });
    expect(petView(null, response().as_of).image).toBe("");
  });
});
