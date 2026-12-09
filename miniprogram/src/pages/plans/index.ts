import { request, message, toast } from "../../services/api";
import { Target } from "../../services/types";
type Plan = { id: string; name: string; target: Target };
Page({
  data: {
    items: [] as Plan[],
    editing: "",
    name: "",
    distance: "",
    minutes: "",
    minPace: "",
    maxPace: "",
    error: "",
    loading: false,
  },
  onLoad(options) {
    if (options.adopt) {
      const t = wx.getStorageSync("suggested_target:v2") as Target;
      if (t) this.fill({ id: "", name: "今日自定目标", target: t });
    }
    void this.load();
  },
  schedule() { wx.navigateTo({ url: "/pages/schedule/index" }); },
  async load() {
    try {
      this.setData({
        items: (await request<{ items: Plan[] }>("GET", "/me/plans?limit=100"))
          .items,
      });
    } catch (e) {
      this.setData({ error: message(e) });
    }
  },
  fill(p: Plan) {
    this.setData({
      editing: p.id,
      name: p.name,
      distance: p.target.distance_m ? String(p.target.distance_m) : "",
      minutes: p.target.duration_s ? String(p.target.duration_s / 60) : "",
      minPace: p.target.min_pace_s_per_km
        ? String(p.target.min_pace_s_per_km)
        : "",
      maxPace: p.target.max_pace_s_per_km
        ? String(p.target.max_pace_s_per_km)
        : "",
    });
  },
  edit(e: WechatMiniprogram.TouchEvent) {
    const p = this.data.items.find((p) => p.id === e.currentTarget.dataset.id);
    if (p) this.fill(p);
  },
  newPlan() {
    this.fill({ id: "", name: "", target: {} });
  },
  input(e: WechatMiniprogram.Input) {
    this.setData({ [e.currentTarget.dataset.field]: e.detail.value });
  },
  async save() {
    this.setData({ loading: true, error: "" });
    try {
      if (!this.data.name.trim()) throw new Error("请填写计划名称");
      const number = (s: string) => (s.trim() ? Number(s) : null);
      const target: Target = {
        distance_m: number(this.data.distance),
        duration_s: this.data.minutes ? Number(this.data.minutes) * 60 : null,
        min_pace_s_per_km: number(this.data.minPace),
        max_pace_s_per_km: number(this.data.maxPace),
      };
      if (Object.values(target).some((v) => v !== null && !Number.isFinite(v)))
        throw new Error("请输入有效数字");
      if (target.distance_m === null && target.duration_s === null)
        throw new Error("距离、时长至少填写一项");
      const body = { name: this.data.name.trim(), target };
      await request(
        this.data.editing ? "PUT" : "POST",
        "/me/plans" + (this.data.editing ? "/" + this.data.editing : ""),
        body,
      );
      toast(new Error("计划已保存"));
      this.newPlan();
      await this.load();
    } catch (e) {
      this.setData({ error: message(e) });
    } finally {
      this.setData({ loading: false });
    }
  },
  async remove(e: WechatMiniprogram.TouchEvent) {
    const id = e.currentTarget.dataset.id;
    wx.showModal({
      title: "停用这个计划？",
      content: "已开始的运动快照会保留。",
      success: (r) => {
        if (r.confirm)
          void request("DELETE", "/me/plans/" + id)
            .then(() => this.load())
            .catch(toast);
      },
    });
  },
});
