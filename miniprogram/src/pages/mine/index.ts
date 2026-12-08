import { features, BASE_FEATURES } from "../../services/features";
import {
  request,
  session,
  login,
  km,
  duration,
  message,
  toast,
} from "../../services/api";
import { localRecords, openLocal } from "../../services/runtime";
type Overview = {
  scope: string;
  week: { record_count: number; distance_m: number; moving_s: number };
  insight: string;
};
Page({
  data: {
    features: { ...BASE_FEATURES },
    logged: false,
    mock: false,
    error: "",
    overview: null as Overview | null,
    km: "0.00",
    time: "00:00",
    progress: [] as Array<{
      plan_id: string;
      credited_runs: number;
      target_runs: number;
      credited_distance_m: number;
      remaining_runs: number;
    }>,
    pending: [] as Array<{ id: string; status: string }>,
  },
  onShow() {
    this.setData({ logged: !!session(), mock: session()?.mock || false });
    void this.load();
  },
  async load() {
    this.setData({ error: "" });
    if (!session()) return;
    try {
      const enabled = await features();
      this.setData({ features: enabled });
      const [o, p] = await Promise.all([
        request<Overview>("GET", "/me/overview"),
        enabled.plans ? request<{
          items: Array<{
            plan_id: string;
            credited_runs: number;
            target_runs: number;
            credited_distance_m: number;
            remaining_runs: number;
          }>;
        }>("GET", "/me/task-progress") : Promise.resolve({ items: [] }),
      ]);
      this.setData({
        overview: o,
        km: km(o.week.distance_m),
        time: duration(o.week.moving_s),
        progress: p.items,
        pending: localRecords()
          .filter((m) => !m.synced && !m.discarded)
          .map((m) => ({
            id: m.id,
            status: m.remoteId ? "待恢复 / 补传" : "仅保存在本机",
          })),
      });
    } catch (e) {
      this.setData({ error: message(e) });
    }
  },
  async signIn() {
    try {
      await login();
      this.setData({ logged: true, mock: session()?.mock || false });
      await this.load();
    } catch (e) {
      toast(e);
    }
  },
  go(e: WechatMiniprogram.TouchEvent) {
    wx.navigateTo({ url: "/pages/" + e.currentTarget.dataset.page + "/index" });
  },
  resume(e: WechatMiniprogram.TouchEvent) {
    const meta = localRecords().find(
      (m) => m.id === e.currentTarget.dataset.id,
    );
    if (meta) {
      try {
        openLocal(meta);
        wx.navigateTo({ url: "/pages/run/index" });
      } catch (error) {
        toast(error);
      }
    }
  },
});
