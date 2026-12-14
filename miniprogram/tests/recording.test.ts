import { describe, it, expect, vi } from "vitest";
import { Journal, StoragePort } from "../src/services/journal";
import { Collector } from "../src/services/collector";
import { SyncService, ApiPort } from "../src/services/sync";
import { Meta, Point, RunEvent } from "../src/services/types";
import { liveStats } from "../src/services/meter";
import { PocketGuard, PocketScreen, ScreenPort } from "../src/services/pocket";
import { Reminders, VoiceQueue, numberClips } from "../src/services/reminders";
import { replayCases } from "../src/dev/fixtures.generated";
class Memory implements StoragePort {
  rows = new Map<string, unknown>();
  limit = 10240;
  failHead = false;
  get(k: string) {
    return this.rows.get(k);
  }
  set(k: string, v: unknown) {
    if (this.failHead && k.endsWith(":head")) throw Error("disk");
    this.rows.set(k, JSON.parse(JSON.stringify(v)));
  }
  remove(k: string) {
    this.rows.delete(k);
  }
  keys() {
    return [...this.rows.keys()];
  }
  capacity() {
    return { usedKB: 0, limitKB: this.limit };
  }
}
const start = Date.parse("2026-11-26T02:00:00Z"),
  iso = (t: number) => new Date(t).toISOString();
function meta(): Meta {
  return {
    id: "local",
    userId: "owner",
    request: {
      client_uuid: "client",
      mode: "free",
      started_at: iso(start),
      recording_source: "replay",
    },
    target: {},
    ackPoint: 0,
    ackEvent: 0,
    synced: false,
    updatedAt: iso(start),
  };
}
const sample = (name: "square" | "paused") =>
  replayCases[name].points.map((p) => ({
    ...p,
    collected_at: iso(start + p.offset_s * 1000),
  }));
function journal(storage = new Memory()) {
  return new Journal(storage, meta(), true);
}

describe("durable local collection", () => {
  it("recovers durable chunk when head write fails and never overwrites it", () => {
    const storage = new Memory(),
      j = journal(storage);
    j.append({ type: "point", value: sample("square")[0] });
    storage.failHead = true;
    expect(() => j.flush()).toThrow();
    storage.failHead = false;
    const recovered = Journal.load(
      storage,
      storage.get("run:v2:owner:local:head") as Meta,
    );
    expect(recovered.points()).toHaveLength(1);
    recovered.append({ type: "point", value: sample("square")[1] });
    recovered.flush();
    expect(Journal.load(storage, recovered.meta).points()).toHaveLength(2);
  });
  it("detects damaged and missing chunks without deleting raw data", () => {
    const s = new Memory(),
      j = journal(s);
    for (const p of sample("square")) {
      j.append({ type: "point", value: p });
      j.flush();
    }
    s.remove("run:v2:owner:local:chunk:000001");
    expect(() => Journal.load(s, j.meta)).toThrow("缺失");
    expect(s.rows.size).toBe(5);
  });
  it("quota failure stops capture and preserves earlier chunks", async () => {
    const s = new Memory(),
      j = journal(s);
    let stop = 0;
    const c = new Collector(
      j,
      {
        start: async () => {},
        stop: async () => {
          stop++;
        },
      },
      () => start,
    );
    c.point(sample("square")[0]);
    j.flush();
    s.limit = 256;
    for (let i = 1; i < 20; i++) c.point(sample("square")[0], start + i * 1000);
    expect(() => c.point(sample("square")[0], start + 20000)).toThrow(
      "本地保存失败",
    );
    expect(Journal.load(s, j.meta).points()).toHaveLength(1);
    expect(stop).toBe(1);
    expect(c.error).toContain("保存失败");
  });
  it("timestamp duration survives delayed timers and hide returns no invented points", async () => {
    const j = journal(),
      c = new Collector(j, undefined, () => start + 100000);
    c.point(sample("square")[0], start);
    await c.hide();
    expect(c.hidden).toBe(true);
    c.point(sample("square")[1], start + 101000);
    expect(j.points()).toHaveLength(1);
    await c.show();
    expect(j.events().map((e) => e.kind)).toEqual(["hide", "show"]);
    await c.end();
    expect(j.ending()?.ended_at).toBe(iso(start + 100000));
    expect(() => c.event("pause")).toThrow("已结束");
  });
  it("throttles callbacks and pauses with persistent ordered events", () => {
    const j = journal();
    let now = start;
    const c = new Collector(j, undefined, () => now);
    c.point(sample("square")[0]);
    now += 500;
    c.point(sample("square")[1]);
    expect(j.points()).toHaveLength(1);
    now += 1000;
    c.pause();
    c.point(sample("square")[1]);
    expect(j.points()).toHaveLength(1);
    now += 1000;
    c.resume();
    c.point(sample("square")[1]);
    expect(j.points().map((p) => p.seq)).toEqual([1, 2]);
    expect(
      Journal.load((j as unknown as { storage: Memory }).storage, j.meta)
        .events()
        .map((e) => e.seq),
    ).toEqual([1, 2]);
  });
});

for (const name of ["square", "paused"] as const)
  it(`local ${name} meter agrees with backend shared fixture`, () => {
    const s = replayCases[name];
    const events = s.events.map((e, i) => ({
      seq: i + 1,
      event_id: "e" + i,
      kind: e.kind,
      occurred_at: iso(start + e.offset_s * 1000),
    })) as RunEvent[];
    const config = undefined;
    const r = liveStats(
      sample(name),
      events,
      iso(start),
      start + s.end_offset_s * 1000,
      config,
    );
    expect(r.elapsed_s).toBe(s.expected.elapsed_s);
    expect(r.moving_s).toBe(s.expected.moving_s);
    expect(r.distance_m).toBeCloseTo(s.expected.effective_distance_m, 1);
  });
it("static drift and old gaps do not add distance or permit pace coaching", () => {
  const a = sample("square")[0],
    points = [
      a,
      {
        ...a,
        seq: 2,
        latitude: a.latitude + 0.000001,
        collected_at: iso(start + 1000),
      },
      { ...sample("square")[2], seq: 3, collected_at: iso(start + 40000) },
    ];
  const r = liveStats(points, [], iso(start), start + 40000);
  expect(r.distance_m).toBe(0);
  expect(r.qualityOk).toBe(false);
  expect(r.pace_s_per_km).toBeNull();
});

function prepared() {
  const j = journal();
  for (const p of sample("square")) j.append({ type: "point", value: p });
  j.append({
    type: "end",
    value: {
      ended_at: iso(start + 40000),
      last_point_seq: 5,
      last_event_seq: 0,
    },
  });
  return j;
}
describe("finite upload with explicit acknowledgements", () => {
  it("keeps offline ended records and retries without changing seq or finish intent", async () => {
    const j = prepared();
    let online = false,
      finishCount = 0;
    const seen: number[] = [];
    const api: ApiPort = {
      async request<T>(method, path, data) {
        if (!online) throw Error("offline");
        if (
          path.startsWith("/runs/") &&
          !path.includes(":") &&
          !path.endsWith("/finish")
        )
          return { state: "running" } as T;
        if (path === "/runs") return { id: "remote", state: "running" } as T;
        if (path.endsWith("points:batch")) {
          const seq = (data as { points: Point[] }).points.map((p) => p.seq);
          seen.push(...seq);
          return { accepted_seqs: seq } as T;
        }
        if (path.endsWith("/finish")) {
          finishCount++;
          return { run: { id: "remote", state: "completed" } } as T;
        }
        throw Error("unexpected");
      },
    };
    const sync = new SyncService(j, api);
    await expect(sync.sync()).rejects.toThrow("offline");
    expect(j.ending()?.last_point_seq).toBe(5);
    online = true;
    await Promise.all([sync.sync(), sync.sync()]);
    expect(j.meta.synced).toBe(true);
    expect(finishCount).toBe(1);
    expect(seen).toEqual([1, 2, 3, 4, 5]);
    expect(j.points()).toHaveLength(5);
  });
  it("does not advance acknowledgement when a batch is incomplete", async () => {
    const j = prepared();
    const api: ApiPort = {
      async request<T>(_m, path) {
        return (
          path === "/runs" ? { id: "remote" } : { accepted_seqs: [1, 2] }
        ) as T;
      },
    };
    await expect(new SyncService(j, api).sync()).rejects.toThrow("未确认");
    expect(j.meta.ackPoint).toBe(0);
    expect(j.meta.synced).toBe(false);
  });
  it("caps failed batch retry at two and preserves raw data", async () => {
    const j = prepared();
    let attempts = 0;
    const api: ApiPort = {
      async request<T>(_m, path) {
        if (
          path.startsWith("/runs/") &&
          !path.includes(":") &&
          !path.endsWith("/finish")
        )
          return { state: "running" } as T;
        if (path === "/runs") return { id: "remote" } as T;
        attempts++;
        throw Error("timeout");
      },
    };
    await expect(new SyncService(j, api).sync()).rejects.toThrow();
    expect(attempts).toBe(2);
    expect(j.points()).toHaveLength(5);
  });
  it("resends retained blocks when server reports a gap", async () => {
    const j = prepared();
    let gap = true;
    const api: ApiPort = {
      async request<T>(_m, path, data) {
        if (
          path.startsWith("/runs/") &&
          !path.includes(":") &&
          !path.endsWith("/finish")
        )
          return { state: "running" } as T;
        if (path === "/runs") return { id: "remote" } as T;
        if (path.endsWith("points:batch"))
          return {
            accepted_seqs: (data as { points: Point[] }).points.map(
              (p) => p.seq,
            ),
          } as T;
        return {
          run: { id: "remote", state: gap ? "awaiting_upload" : "completed" },
        } as T;
      },
    };
    const s = new SyncService(j, api);
    await expect(s.sync()).rejects.toThrow("待补传");
    expect(j.meta.ackPoint).toBe(0);
    gap = false;
    await s.sync();
    expect(j.meta.synced).toBe(true);
  });
});

describe("pocket controls and recovery", () => {
  it("ordinary taps and sliding alone do not unlock, long hold plus slide expires", () => {
    const g = new PocketGuard();
    g.touchStart(1000);
    g.touchEnd(1200);
    expect(g.slide(100, 1300)).toBe(false);
    g.touchStart(2000);
    expect(g.touchEnd(2800)).toBe(true);
    expect(g.slide(94, 2900)).toBe(false);
    expect(g.slide(100, 3000)).toBe(true);
    expect(g.tick(22999)).toBe(false);
    expect(g.tick(23000)).toBe(true);
    g.touchStart(24000);
    g.touchEnd(25000);
    expect(g.slide(100, 31000)).toBe(false);
  });
  it("persists original brightness and restores after process restart", async () => {
    const s = new Memory(),
      calls: unknown[] = [];
    const port: ScreenPort = {
      getBrightness: async () => 0.8,
      setBrightness: async (v) => {
        calls.push(v);
      },
      keepScreenOn: async (v) => {
        calls.push(v);
      },
    };
    await new PocketScreen(port, s).enter();
    expect(s.get("screen_restore:v2")).toBe(0.8);
    await new PocketScreen(port, s).recover();
    expect(calls).toEqual([true, 0.12, 0.8, false]);
    expect(s.get("screen_restore:v2")).toBeUndefined();
  });
  it("retains recovery value if restore fails", async () => {
    const s = new Memory();
    s.set("screen_restore:v2", 0.6);
    const port: ScreenPort = {
      getBrightness: async () => 0.1,
      setBrightness: async () => {
        throw Error("screen");
      },
      keepScreenOn: async () => {},
    };
    await expect(new PocketScreen(port, s).exit(false)).rejects.toThrow();
    expect(s.get("screen_restore:v2")).toBe(0.6);
  });
});
const stats = {
  distance_m: 500,
  moving_s: 150,
  pace_s_per_km: 200,
  qualityOk: true,
  splits: [],
};
it("requires sustained pace deviation and cooldown; bad quality never prompts faster", () => {
  const r = new Reminders({ min_pace_s_per_km: 300, max_pace_s_per_km: 600 });
  expect(r.tick(stats, 0)).toHaveLength(0);
  expect(r.tick(stats, 19999)).toHaveLength(0);
  expect(r.tick(stats, 20000)[0].clips).toEqual(["fast"]);
  expect(r.tick(stats, 30000)).toHaveLength(0);
  expect(r.tick({ ...stats, qualityOk: false }, 50000)[0].clips).toEqual([
    "gps",
  ]);
  expect(
    r.tick({ ...stats, pace_s_per_km: 700, qualityOk: false }, 70000),
  ).toHaveLength(0);
});
it("kilometre and goal reminders dedupe and speech number composition is offline", () => {
  const r = new Reminders({ distance_m: 1000 });
  const s = {
    ...stats,
    distance_m: 1000,
    splits: [{ kilometre: 1, pace_s_per_km: 321 }],
  };
  expect(r.tick(s, 10000).map((r) => r.id)).toEqual(["km:1", "goal"]);
  expect(r.tick(s, 11000)).toHaveLength(0);
  expect(numberClips(105)).toEqual(["n1", "hundred", "n0", "n5"]);
  expect(numberClips(59)).toEqual(["n5", "n10", "n9"]);
});
it("requires every configured goal: partial targets never fire in either order", () => {
  const both = { distance_m: 1000, duration_s: 600 };
  const r1 = new Reminders(both);
  expect(r1.tick({ ...stats, distance_m: 1000, moving_s: 300 }, 0)).toHaveLength(
    0,
  );
  expect(r1.tick({ ...stats, distance_m: 1000, moving_s: 600 }, 1000)[0].id).toBe(
    "goal",
  );
  const r2 = new Reminders(both);
  expect(r2.tick({ ...stats, distance_m: 300, moving_s: 600 }, 0)).toHaveLength(
    0,
  );
  expect(r2.tick({ ...stats, distance_m: 1000, moving_s: 600 }, 1000)[0].id).toBe(
    "goal",
  );
  const r3 = new Reminders(both);
  expect(r3.tick({ ...stats, distance_m: 900, moving_s: 540 }, 0)[0].id).toBe(
    "near",
  );
  expect(r3.tick({ ...stats, distance_m: 1000, moving_s: 700 }, 1000)[0].id).toBe(
    "goal",
  );
  expect(r3.tick({ ...stats, distance_m: 1000, moving_s: 700 }, 2000)).toHaveLength(
    0,
  );
});
it("uses whole-run average pace for goal bounds, not recent pace", () => {
  const base = { distance_m: 1000, duration_s: 600 };
  // 1000 m in 600 s = 600 s/km average pace.
  const ok = new Reminders({
    ...base,
    min_pace_s_per_km: 300,
    max_pace_s_per_km: 600,
  });
  expect(
    ok.tick(
      { ...stats, distance_m: 1000, moving_s: 600, pace_s_per_km: 250 },
      0,
    )[0].id,
  ).toBe("goal");
  const tooSlow = new Reminders({
    ...base,
    min_pace_s_per_km: 300,
    max_pace_s_per_km: 600,
  });
  expect(
    tooSlow.tick(
      { ...stats, distance_m: 1000, moving_s: 900, pace_s_per_km: 350 },
      0,
    ),
  ).toHaveLength(0);
  const tooFast = new Reminders({
    ...base,
    min_pace_s_per_km: 300,
    max_pace_s_per_km: 600,
  });
  expect(
    tooFast.tick(
      { ...stats, distance_m: 3000, moving_s: 600, pace_s_per_km: 550 },
      0,
    ),
  ).toHaveLength(0);
});
it("ignores goal and near when metrics are missing or not computable", () => {
  const r = new Reminders({
    distance_m: 1000,
    duration_s: 600,
    min_pace_s_per_km: 300,
  });
  expect(r.tick({ ...stats, distance_m: 0, moving_s: 600 }, 0)).toHaveLength(0);
  expect(
    r.tick({ ...stats, distance_m: NaN, moving_s: NaN }, 1000),
  ).toHaveLength(0);
  const noGoal = new Reminders({});
  expect(noGoal.tick({ ...stats, distance_m: 5000, moving_s: 5000 }, 0)).toHaveLength(
    0,
  );
});
it("pauses and bad GPS suppress goal reminders", () => {
  const r = new Reminders({ distance_m: 1000 });
  expect(
    r.tick({ ...stats, distance_m: 1000 }, 0, true),
  ).toHaveLength(0);
  expect(
    r.tick({ ...stats, distance_m: 1000, qualityOk: false }, 1000)[0].clips,
  ).toEqual(["gps"]);
  expect(r.tick({ ...stats, distance_m: 1000 }, 2000)[0].id).toBe("goal");
});
it("disabled voice queue keeps reminders silent", async () => {
  const play = vi.fn(() => Promise.resolve());
  const q = new VoiceQueue({ play, stop: () => {} });
  q.enabled = false;
  q.enqueue([
    { id: "goal", priority: 3, expires: Date.now() + 15000, clips: ["goal"], text: "x" },
  ]);
  await Promise.resolve();
  expect(play).not.toHaveBeenCalled();
});
it("voice queue drops duplicate and expired reminders, stops without backlog", async () => {
  let now = 100,
    release: () => void = () => {};
  const play = vi.fn(
      () =>
        new Promise<void>((r) => {
          release = r;
        }),
    ),
    stop = vi.fn();
  const q = new VoiceQueue({ play, stop }, () => now);
  const reminder = {
    id: "same",
    priority: 1,
    expires: 200,
    clips: ["n1"],
    text: "one",
  };
  q.enqueue([reminder, reminder]);
  expect(play).toHaveBeenCalledTimes(1);
  q.enqueue([{ ...reminder, id: "old", expires: 90 }]);
  q.stop();
  now = 300;
  release();
  await Promise.resolve();
  await Promise.resolve();
  expect(play).toHaveBeenCalledTimes(1);
  expect(stop).toHaveBeenCalledOnce();
});
it("reconciles a finished server after lost local acknowledgements without appending", async () => {
  const j = prepared();
  j.saveMeta({ remoteId: "remote" });
  const paths: string[] = [];
  const api: ApiPort = {
    async request<T>(method, path) {
      paths.push(method + " " + path);
      return (
        method === "GET"
          ? { state: "completed" }
          : { run: { id: "remote", state: "completed" } }
      ) as T;
    },
  };
  await new SyncService(j, api).sync();
  expect(paths).toEqual(["GET /runs/remote", "POST /runs/remote/finish"]);
  expect(j.meta.synced).toBe(true);
  expect(j.meta.ackPoint).toBe(5);
});
it("keeps screen recovery metadata when disabling keep-awake fails", async () => {
  const s = new Memory();
  s.set("screen_restore:v2", 0.6);
  const port: ScreenPort = {
    getBrightness: async () => 0.6,
    setBrightness: async () => {},
    keepScreenOn: async () => {
      throw Error("device");
    },
  };
  await expect(new PocketScreen(port, s).exit(false)).rejects.toThrow();
  expect(s.get("screen_restore:v2")).toBe(0.6);
});
it("resets partial laps at pauses and counts an ordered full square only once", () => {
  const points = sample("square"),
    config = {
      checkpoints: points.slice(0, 4).map((p) => ({ ...p, radius_m: 7 })),
      direction: "forward" as const,
      debounce_seconds: 2,
    };
  expect(
    liveStats(points, [], iso(start), start + 40000, config).lap_count,
  ).toBe(1);
  const events: RunEvent[] = [
    {
      seq: 1,
      event_id: "pause",
      kind: "pause",
      occurred_at: iso(start + 15000),
    },
    {
      seq: 2,
      event_id: "resume",
      kind: "resume",
      occurred_at: iso(start + 25000),
    },
  ];
  expect(
    liveStats(points, events, iso(start), start + 40000, config).lap_count,
  ).toBe(0);
});
it("stops accepting points if the device wall clock moves backwards", () => {
  const j = journal(),
    c = new Collector(j);
  c.point(sample("square")[0], start + 2000);
  c.point(sample("square")[1], start);
  expect(j.points()).toHaveLength(1);
  expect(c.error).toContain("时钟回退");
});
it("cancels a pending privacy request before it can start foreground location", async () => {
  const { ForegroundLocation } = await import("../src/services/device");
  let approve: () => void = () => {};
  const authorize = vi.fn(),
    startLocationUpdate = vi.fn();
  vi.stubGlobal("wx", {
    requirePrivacyAuthorize: (o: { success: () => void }) => {
      approve = o.success;
    },
    authorize,
    startLocationUpdate,
    stopLocationUpdate: (o: { success: () => void }) => o.success(),
  });
  try {
    const device = new ForegroundLocation();
    const pending = device.start(
      () => {},
      () => {},
    );
    await device.stop();
    approve();
    await expect(pending).rejects.toThrow("启动已取消");
    expect(authorize).not.toHaveBeenCalled();
    expect(startLocationUpdate).not.toHaveBeenCalled();
  } finally {
    vi.unstubAllGlobals();
  }
});
it("concurrent hide callbacks persist one interruption event", async () => {
  const j = journal(),
    c = new Collector(j, { start: async () => {}, stop: async () => {} });
  await Promise.all([c.hide(), c.hide()]);
  expect(j.events().map((e) => e.kind)).toEqual(["hide"]);
});
it("leaving during brightness setup cannot start a background collector", async () => {
  const { RunRuntime } = await import("../src/services/runtime");
  const store = new Memory();
  let brightness: (v: { value: number }) => void = () => {};
  const privacy = vi.fn(),
    keep: boolean[] = [];
  vi.stubGlobal("wx", {
    getStorageSync: (k: string) => store.get(k),
    setStorageSync: (k: string, v: unknown) => store.set(k, v),
    removeStorageSync: (k: string) => store.remove(k),
    getScreenBrightness: (o: { success: typeof brightness }) => {
      brightness = o.success;
    },
    setScreenBrightness: (o: { success: () => void }) => o.success(),
    setKeepScreenOn: (o: { keepScreenOn: boolean; success: () => void }) => {
      keep.push(o.keepScreenOn);
      o.success();
    },
    stopLocationUpdate: (o: { success: () => void }) => o.success(),
    requirePrivacyAuthorize: privacy,
  });
  try {
    const m = meta();
    m.request.recording_source = "foreground";
    const r = new RunRuntime(new Journal(new Memory(), m, true));
    const pending = r.activate();
    await r.hide();
    brightness({ value: 0.8 });
    await pending;
    expect(privacy).not.toHaveBeenCalled();
    expect(r.ready).toBe(false);
    expect(keep.slice(-1)).toEqual([false]);
    expect(store.get("screen_restore:v2")).toBeUndefined();
  } finally {
    vi.unstubAllGlobals();
  }
});
