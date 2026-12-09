import { request, message } from "../../services/api";
import { uuid } from "../../services/types";
type Entry = { date: string; kind: "train" | "rest"; distance: string; minutes: string };
type Item = { id: string; date: string; kind: "train" | "rest"; target: { distance_m?: number; duration_s?: number } | null; completed_run_id: string | null };
type Version = { items: Item[]; id: string; version: number; goal: string; confirmed_at: string | null; based_content_version: number; based_schedule_version: number };
type Plan = { id: string; name: string; status: string; content_version: number; schedule_version: number; delay_days: number; items: Item[]; versions: Version[] };
const today = () => new Date(Date.now() + 8 * 3600000).toISOString().slice(0, 10);
let pending: { signature: string; key: string } | undefined;
const confirmations: Record<string, string> = {};
Page({
  data: { plans: [] as Plan[], entries: [{ date: today(), kind: "train", distance: "", minutes: "" }] as Entry[], name: "", goal: "", editing: "", contentVersion: 0, scheduleVersion: 0, loading: false, error: "", notice: "", nextOffset: null as number | null },
  onShow() { void this.load().catch(e => this.setData({ error: message(e) })); },
  async load(append = false) {
    const response = await request<{ items: Plan[]; next_offset: number | null }>("GET", `/me/personal-plans?limit=50&offset=${append ? this.data.nextOffset || 0 : 0}`);
    this.setData({ plans: append ? [...this.data.plans, ...response.items] : response.items, nextOffset: response.next_offset });
  },
  more() { void this.load(true).catch(e => this.setData({ error: message(e) })); },
  input(e: WechatMiniprogram.Input) { this.setData({ [e.currentTarget.dataset.field]: e.detail.value }); },
  entryInput(e: WechatMiniprogram.Input) {
    const entries = [...this.data.entries];
    const index = Number(e.currentTarget.dataset.index);
    entries[index] = { ...entries[index], [e.currentTarget.dataset.field]: e.detail.value };
    this.setData({ entries });
  },
  add(e: WechatMiniprogram.TouchEvent) {
    this.setData({ entries: [...this.data.entries, { date: this.data.entries[this.data.entries.length - 1]?.date || today(), kind: e.currentTarget.dataset.kind, distance: "", minutes: "" }] });
  },
  remove(e: WechatMiniprogram.TouchEvent) {
    this.setData({ entries: this.data.entries.filter((_, i) => i !== Number(e.currentTarget.dataset.index)) });
  },
  reset() {
    pending = undefined;
    this.setData({ name: "", goal: "", editing: "", contentVersion: 0, scheduleVersion: 0, entries: [{ date: today(), kind: "train", distance: "", minutes: "" }] });
  },
  edit(e: WechatMiniprogram.TouchEvent) {
    const plan = this.data.plans.find(p => p.id === e.currentTarget.dataset.id);
    if (!plan) return;
    const current = plan.versions.find(v => v.version === plan.content_version);
    pending = undefined;
    this.setData({ editing: plan.id, name: plan.name, goal: current?.goal || "", contentVersion: plan.content_version, scheduleVersion: plan.schedule_version, entries: plan.items.map(i => ({ date: i.date, kind: i.kind, distance: i.target?.distance_m ? String(i.target.distance_m) : "", minutes: i.target?.duration_s ? String(i.target.duration_s / 60) : "" })) });
  },
  async save() {
    if (this.data.loading) return;
    this.setData({ loading: true, error: "", notice: "" });
    try {
      if (!this.data.name.trim() || !this.data.goal.trim()) throw new Error("请填写名称和长期目标");
      const items = this.data.entries.map(e => {
        const distance = e.distance.trim() ? Number(e.distance) : null;
        const duration = e.minutes.trim() ? Number(e.minutes) * 60 : null;
        if (e.kind === "train" && ((!distance && !duration) || (distance !== null && (!Number.isFinite(distance) || distance <= 0)) || (duration !== null && (!Number.isInteger(duration) || duration < 60)))) throw new Error("训练项请填写有效的距离或时长，时长至少一分钟");
        return { date: e.date, kind: e.kind, target: e.kind === "train" ? { distance_m: distance, duration_s: duration } : null };
      });
      const body = { name: this.data.name.trim(), goal: this.data.goal.trim(), plan_id: this.data.editing || null, expected_content_version: this.data.contentVersion, expected_schedule_version: this.data.scheduleVersion, items };
      const signature = JSON.stringify(body);
      if (pending?.signature !== signature) pending = { signature, key: uuid() };
      await request("POST", "/me/personal-plans/drafts", { ...body, request_key: pending!.key });
      await this.load();
      this.reset();
      this.setData({ notice: "草稿已保存，确认后才成为正式计划。" });
    } catch (e) { this.setData({ error: message(e) }); }
    finally { this.setData({ loading: false }); }
  },
  async confirm(e: WechatMiniprogram.TouchEvent) {
    if (this.data.loading) return;
    const plan = this.data.plans.find(p => p.id === e.currentTarget.dataset.plan);
    const version = plan?.versions.find(v => v.id === e.currentTarget.dataset.version);
    if (!plan || !version) return;
    const yes = await new Promise<boolean>(resolve => wx.showModal({ title: "确认这份日程？", content: "确认后成为正式计划。旧版本会保留；已顺延时过期草稿不能覆盖最新日程。", success: r => resolve(r.confirm), fail: () => resolve(false) }));
    if (!yes) return;
    this.setData({ loading: true, error: "", notice: "" });
    try {
      confirmations[version.id] ||= uuid();
      await request("POST", `/me/personal-plans/${plan.id}/versions/${version.id}:confirm`, { expected_content_version: version.based_content_version, expected_schedule_version: version.based_schedule_version, request_key: confirmations[version.id] });
      await this.load();
      this.setData({ notice: "已确认正式日程。" });
    } catch (error) { this.setData({ error: message(error) }); }
    finally { this.setData({ loading: false }); }
  },
});
