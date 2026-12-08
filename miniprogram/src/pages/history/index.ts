import { request, km, duration, message } from "../../services/api";
import { ServerRun } from "../../services/types";
import { currentMonth, shanghaiDate, recordStatus, reasonText } from "../../services/records";
type Item = { id: string; date: string; distance: string; time: string; state: string; source: string; reasons: string; invalid: boolean };
type Summary = { valid_count: number; invalid_count: number; replay_count: number; distance_m: number; moving_s: number };
Page({
  data: {
    month: currentMonth(), maxMonth: currentMonth(), generation: 0,
    items: [] as Item[], next: 0 as number | null, error: "", loading: false,
    summary: null as Summary | null, distance: "0.00", moving: "00:00",
  },
  onLoad() { void this.reload(); },
  onUnload() { this.setData({ generation: this.data.generation + 1 }); },
  async monthChange(e: WechatMiniprogram.PickerChange) {
    this.setData({ month: String(e.detail.value) });
    await this.reload();
  },
  async reload() {
    this.setData({ generation: this.data.generation + 1, items: [], next: 0, loading: false, summary: null, error: "", distance: "0.00", moving: "00:00" });
    await this.load();
  },
  async load() {
    if (this.data.next === null || this.data.loading) return;
    const generation = this.data.generation;
    const month = this.data.month;
    this.setData({ loading: true, error: "" });
    try {
      const result = await request<{ items: ServerRun[]; next_offset: number | null; summary: Summary }>(
        "GET", `/me/runs?month=${month}&limit=20&offset=${this.data.next}`,
      );
      if (generation !== this.data.generation) return;
      this.setData({
        items: [...this.data.items, ...result.items.map(r => ({
          id: r.id, date: shanghaiDate(r.started_at),
          distance: r.statistics ? km(r.statistics.effective_distance_m) : "—",
          time: r.statistics ? duration(r.statistics.moving_s) : "—",
          state: recordStatus(r), invalid: r.validity?.status === "invalid",
          reasons: reasonText(r.validity?.reasons || []),
          source: r.snapshot.recording_source === "replay" ? "DEMO 回放" : "前台记录",
        }))],
        next: result.next_offset, summary: result.summary,
        distance: km(result.summary.distance_m), moving: duration(result.summary.moving_s),
      });
    } catch (e) {
      if (generation === this.data.generation) this.setData({ error: message(e) });
    } finally {
      if (generation === this.data.generation) this.setData({ loading: false });
    }
  },
  detail(e: WechatMiniprogram.TouchEvent) {
    wx.navigateTo({ url: "/pages/result/index?id=" + e.currentTarget.dataset.id });
  },
});
