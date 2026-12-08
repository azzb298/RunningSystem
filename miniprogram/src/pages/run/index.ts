import { current, RunRuntime, clearFinished } from "../../services/runtime";
import { km, duration, pace, message, toast, cachedCatalog } from "../../services/api";
import { MapVenue, RouteLine, runMap } from "../../services/run-map";
import { Coordinate } from "../../services/types";
let run: RunRuntime | undefined,
  timer: ReturnType<typeof setInterval> | undefined;
let venue: MapVenue | undefined, mapVersion = 0, mapKey = "";
let frame: ReturnType<typeof runMap> | undefined;
type MapMarker = Coordinate & {
  id: number; iconPath: string; width: number; height: number;
  label: { content: string; color: string; bgColor: string; padding: number; borderRadius: number };
};
Page({
  data: {
    distance: "0.00",
    elapsed: "00:00",
    moving: "00:00",
    pace: "—",
    laps: "—",
    paused: false,
    collecting: false,
    voiceEnabled: true,
    pocket: false,
    locked: true,
    armed: false,
    ended: false,
    synced: false,
    error: "",
    notice: "",
    source: "",
    status: "",
    reminder: "",
    points: 0,
    ack: 0,
    mapReady: false,
    mapFollow: true,
    mapLatitude: 0,
    mapLongitude: 0,
    mapTitle: "场地与路线",
    mapDemo: false,
    mapTruncated: false,
    mapError: "",
    mapHasPoint: false,
    mapLines: [] as RouteLine[],
    mapPolygons: [] as Array<{ points: Coordinate[]; fillColor: string; strokeColor: string; strokeWidth: number }>,
    mapMarkers: [] as MapMarker[],
  },
  onShow() {
    try {
      run = current();
    } catch (error) {
      this.setData({ error: message(error) });
      return;
    }
    if (!run) {
      this.setData({ error: "没有待处理的本地记录，请返回跑步页。" });
      return;
    }
    const version = ++mapVersion;
    venue = undefined;
    mapKey = "";
    frame = undefined;
    this.setData({ mapFollow: true, mapReady: false, mapError: "" });
    void this.loadMapVenue(run, version);
    void run.activate().then(() => this.refresh());
    this.refresh();
    timer = setInterval(() => this.refresh(), 1000);
  },
  onHide() {
    mapVersion++;
    if (timer) clearInterval(timer);
    timer = undefined;
    void run?.hide();
  },
  onUnload() {
    mapVersion++;
    if (timer) clearInterval(timer);
    timer = undefined;
    void run?.hide();
  },
  refresh() {
    if (!run) return;
    const s = run.stats(),
      j = run.journal;
    this.setData({
      distance: km(s.distance_m),
      elapsed: duration(s.elapsed_s),
      moving: duration(s.moving_s),
      pace: pace(s.pace_s_per_km),
      laps: s.lap_count === null ? "—" : String(s.lap_count),
      paused: run.collector.paused,
      collecting: run.ready && !run.collector.stopped,
      voiceEnabled: run.voiceEnabled,
      pocket: run.pocket,
      locked: run.guard.locked,
      ended: !!j.ending(),
      synced: j.meta.synced,
      error: run.error || run.captureError || run.collector.error,
      notice: j.meta.notice || "",
      source:
        j.meta.request.recording_source === "replay"
          ? "DEMO · 合成轨迹回放"
          : "前台定位 · 切出与锁屏不保证采集",
      status: j.meta.synced
        ? "服务端已保存"
        : j.ending()
          ? "本地已结束 · 待同步"
          : "本地记录中",
      reminder: run.lastReminder,
      points: j.points().length,
      ack: j.meta.ackPoint,
    });
    this.refreshMap();
  },
  async loadMapVenue(record: RunRuntime, version: number) {
    const id = record.journal.meta.request.venue_id;
    if (!id) return;
    try {
      const catalog = await cachedCatalog<{ items: Array<MapVenue & { id: string }> }>("/venues?limit=100");
      if (version !== mapVersion || run !== record) return;
      venue = catalog.value.items.find((v) => v.id === id);
      mapKey = "";
      this.refreshMap();
    } catch {
      // The saved venue boundary and local route remain usable when offline.
    }
  },
  refreshMap() {
    if (!run) return;
    const j = run.journal, points = j.points(), events = j.events();
    const key = `${points.length}:${events.length}:${j.meta.server?.snapshot.venue ? 1 : 0}`;
    if (key === mapKey) return;
    mapKey = key;
    const first = !this.data.mapReady;
    const geometry = j.meta.server?.snapshot.venue;
    frame = runMap(points, events, { ...venue, ...geometry });
    const markers: MapMarker[] = [];
    const marker = (id: number, p: Coordinate, name: string, icon: string): MapMarker => ({
      id, latitude: p.latitude, longitude: p.longitude,
      iconPath: `/assets/icons/${icon}-green.png`, width: 26, height: 26,
      label: { content: name, color: "#167d3e", bgColor: "#ffffff", padding: 5, borderRadius: 6 },
    });
    if (frame.entrance) markers.push(marker(1, frame.entrance, "场地入口", "pin"));
    if (frame.latest) markers.push(marker(2, frame.latest,
      j.meta.request.recording_source === "replay" ? "回放点" : "最新记录点", "run"));
    const patch = {
      mapReady: !!frame.center,
      mapTitle: venue?.name || (j.meta.request.venue_id ? "所选操场" : "本次跑步路线"),
      mapDemo: !!geometry?.is_demo || !!venue?.is_demo || j.meta.request.recording_source === "replay",
      mapTruncated: frame.truncated,
      mapHasPoint: !!frame.latest,
      mapLines: frame.lines,
      mapPolygons: frame.boundary.length >= 3 ? [{ points: frame.boundary, fillColor: "#167d3e12", strokeColor: "#167d3e88", strokeWidth: 2 }] : [],
      mapMarkers: markers,
      ...(frame.center && (first || this.data.mapFollow) ? { mapLatitude: frame.center.latitude, mapLongitude: frame.center.longitude } : {}),
    };
    this.setData(patch, () => {
      if (first && frame?.center && !this.data.pocket) this.fitMap(true);
    });
  },
  mapRegion(e: WechatMiniprogram.RegionChange) {
    if (e.causedBy === "gesture" || e.causedBy === "drag" || e.causedBy === "scale")
      this.setData({ mapFollow: false });
  },
  fitMap(initial?: boolean | WechatMiniprogram.TouchEvent) {
    if (!frame?.center || this.data.pocket) return;
    this.setData({ mapFollow: initial === true });
    wx.createMapContext("run-map", this).includePoints({
      points: frame.extent, padding: [40, 36, 40, 36],
      success: () => this.setData({ mapError: "" }),
      fail: () => this.setData({ mapError: "地图视野调整失败，可手动拖动或缩放。" }),
    });
  },
  followMap() {
    if (!frame?.center || this.data.pocket) return;
    const point = frame.latest || frame.center;
    this.setData({ mapFollow: true, mapLatitude: point.latitude, mapLongitude: point.longitude });
    // Fit a small viewing area around a known coordinate. Unlike device-location
    // APIs, this also works when GPS permission is unavailable; no new GPS fix.
    wx.createMapContext("run-map", this).includePoints({
      points: [
        { latitude: Math.max(-90, point.latitude - 0.001), longitude: Math.max(-180, point.longitude - 0.001) },
        { latitude: Math.min(90, point.latitude + 0.001), longitude: Math.min(180, point.longitude + 0.001) },
      ],
      padding: [30, 30, 30, 30],
      success: () => this.setData({ mapError: "" }),
      fail: () => this.setData({ mapError: "地图视野调整失败，可手动拖动查看。" }),
    });
  },
  mapFailed() {
    this.setData({ mapError: "地图暂未加载，请检查网络或稍后返回。运动记录会继续保存。" });
  },
  permitted() {
    if (run?.pocket && run.guard.locked) {
      toast(new Error("先长按，再滑动解锁"));
      return false;
    }
    return !!run;
  },
  pause() {
    if (!this.permitted()) return;
    try {
      if (run!.collector.paused) run!.collector.resume();
      else run!.collector.pause();
      this.refresh();
    } catch (e) {
      toast(e);
    }
  },
  async retryCapture() {
    if (!this.permitted()) return;
    await run?.activate();
    this.refresh();
  },
  voice() {
    if (!this.permitted()) return;
    run?.toggleVoice();
    this.refresh();
  },
  async pocket() {
    if (!run) return;
    try {
      if (run.pocket) {
        if (!this.permitted()) return;
        await run.exitPocket();
      } else await run.enterPocket();
      this.refresh();
    } catch (e) {
      toast(e);
    }
  },
  holdStart() {
    run?.guard.touchStart(Date.now());
  },
  holdEnd() {
    this.setData({ armed: run?.guard.touchEnd(Date.now()) || false });
  },
  slide(e: WechatMiniprogram.SliderChange) {
    if (run?.guard.slide(e.detail.value, Date.now())) {
      this.setData({ armed: false });
      this.refresh();
    }
  },
  async finish() {
    if (!this.permitted()) return;
    wx.showModal({
      title: "结束并保存本次运动？",
      content: "会先保存到本机，再与服务端对账。校园计入以服务端判定为准。",
      success: (r) => {
        if (r.confirm) void this.end();
      },
    });
  },
  async end() {
    if (!run) return;
    try {
      await run.end();
    } catch (e) {
      run.error = message(e);
    }
    this.refresh();
    if (run.journal.meta.synced) this.result();
  },
  async sync() {
    try {
      await run?.sync();
    } catch (e) {
      toast(e);
    }
    this.refresh();
  },
  result() {
    if (run?.journal.meta.remoteId)
      wx.navigateTo({
        url: "/pages/result/index?id=" + run.journal.meta.remoteId,
      });
  },
  abandon() {
    if (!this.permitted()) return;
    wx.showModal({
      title: "放弃此条异常记录？",
      content:
        "服务端将标为放弃且不计入；本地分块仍保留用于排查，不会删除轨迹。需要联网确认。",
      success: (r) => {
        if (r.confirm)
          void run
            ?.abandon()
            .then(() => wx.switchTab({ url: "/pages/home/index" }))
            .catch(toast);
      },
    });
  },
  back() {
    if (run?.journal.meta.synced) clearFinished();
    wx.switchTab({ url: "/pages/home/index" });
  },
});
