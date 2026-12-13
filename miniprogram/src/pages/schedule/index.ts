import { request, message } from "../../services/api";
import { uuid } from "../../services/types";
import { features } from "../../services/features";
type Entry = { date: string; kind: "train" | "rest"; distance: string; minutes: string };
type Item = { id: string; date: string; kind: "train" | "rest"; target: { distance_m?: number; duration_s?: number } | null; completed_run_id: string | null };
type Version = { items: Item[]; id: string; version: number; goal: string; confirmed_at: string | null; source?: string | null; based_content_version: number; based_schedule_version: number };
type JobItem = { date?: unknown; kind?: unknown; completed?: unknown; completed_run_id?: unknown; target?: { distance_m?: unknown; duration_s?: unknown } | null };
type Citation = { chunk_id: string; source_key?: string | null; title?: string | null; version?: string | number | null; source_url?: string | null; body?: string | null };
type Job = {
  id: string; kind: "generate" | "adjust"; state: string; decision: string;
  plan_id: string | null; draft_version_id: string | null; created_at?: string | null;
  reason?: string | null; failure_message?: string | null; failure_code?: string | null;
  missing_evidence?: boolean | null; evidence_notice?: string | null;
  result?: { version_id?: string; items?: JobItem[]; reason?: string | null; citations?: string[] | null; missing_evidence?: boolean | null; evidence_notice?: string | null } | null;
  before?: { delay_days?: number; items?: JobItem[] } | null;
  after?: { items?: JobItem[] } | null;
  citations?: Citation[] | null;
  input_snapshot?: { base_content_version?: number; base_schedule_version?: number; constraints?: { max_session_duration_s?: number } | null; goal?: string | null } | null;
};
type Plan = { id: string; name: string; goal?: string; status: string; content_version: number; schedule_version: number; delay_days: number; items: Item[]; versions: Version[] };
type Compare = { date: string; before: string; after: string; changed: boolean };
type Card = {
  id: string; kind: string; state: string; stateLabel: string; planId: string; base: string; reason: string; evidenceNotice: string; actions: boolean;
  changes: Compare[]; proposed: Array<{ date: string; text: string; changed: boolean }>; removed: Array<{ date: string; text: string }>; preserved: Array<{ date: string; text: string }>;
  citations: Array<{ chunkId: string; source: string; version: string; text: string; url: string }>;
};
type Follow = { at: number; attempts: number; timer?: ReturnType<typeof setTimeout> };
type ScheduleData = {
  plans: Plan[]; entries: Entry[]; name: string; goal: string; editing: string; contentVersion: number; scheduleVersion: number;
  loading: boolean; error: string; notice: string; nextOffset: number | null;
  ai: boolean; capabilitiesLoaded: boolean;
  startDate: string; endDate: string; availableDates: string[]; restDates: string[]; availableInput: string;
  maxDistance: string; maxMinutes: string; maxConsecutive: string; fullCoverage: boolean;
  jobs: Job[]; cards: Card[]; focusJob: string; follow: Record<string, Follow>;
  feedback: null | { runId: string; feeling: string; label: string };
  activePlans: Plan[]; selectedPlan: string;
  /** Next job-list offset for the explicit "load more" control (null = all loaded). */
  moreJobs: number | null; loadingMoreJobs: boolean;
};
const FEELINGS: Record<string, string> = { easy: "轻松", moderate: "适中", hard: "较吃力" };
/** Upper bound of ACTUAL status GETs per job (explicit refresh beyond it stays available). */
const POLL_MAX = 30;
const JOB_PAGE = 50;
/** Per-page flag kept off the reactive `data` object (setData never overwrites it). */
const VISIBLE = new WeakMap<object, boolean>();
const seen = (page: object) => VISIBLE.get(page) === true;
const safe = (v: unknown, fallback = "") => (typeof v === "string" || typeof v === "number" ? String(v) : fallback);
const isoDate = (v: unknown) => { const s = safe(v); return /^\d{4}-\d{2}-\d{2}$/.test(s) ? s : ""; };
/** Real calendar date check: rejects 2026-02-30 and other non-existent days. */
const realDate = (v: unknown) => {
  const s = isoDate(v);
  if (!s) return false;
  const d = new Date(s + "T00:00:00Z");
  return !Number.isNaN(d.getTime()) && d.toISOString().slice(0, 10) === s;
};
const seconds = (v: unknown) => { const n = Number(v); return Number.isFinite(n) && n > 0 ? n : 0; };
const today = () => new Date(Date.now() + 8 * 3600000).toISOString().slice(0, 10);
const shift = (day: string, days: number) => { const d = new Date(day + "T00:00:00Z"); d.setUTCDate(d.getUTCDate() + days); return d.toISOString().slice(0, 10); };
const uri = (s: string) => /^[a-z][a-z0-9+.-]*:\/\//i.test(s);
const isOpen = (job: Job) => job.state === "pending" || job.state === "processing";
/** Plain-text view of a generated item; values are rendered as data only. */
function itemText(item: JobItem | undefined | null): string {
  if (!item || typeof item !== "object") return "—";
  if (item.kind === "rest") return "休息";
  const t = item.target || {};
  const parts = [seconds(t.distance_m) ? Math.round(seconds(t.distance_m)) + " 米" : "", seconds(t.duration_s) ? Math.round(seconds(t.duration_s) / 6) / 10 + " 分钟" : ""].filter(Boolean);
  return "训练 · " + (parts.length ? parts.join(" · ") : "目标未给出");
}
const completed = (item: JobItem | undefined | null) => !!item && typeof item === "object" && (item.completed === true || !!item.completed_run_id);
function itemMap(items: JobItem[] | undefined | null) {
  const map: Record<string, string> = {};
  for (const item of Array.isArray(items) ? items : []) {
    const day = isoDate(item?.date);
    if (day) map[day] = itemText(item);
  }
  return map;
}
/** Used citations only: job.result.citations lists used chunk IDs; job.citations is the full retrieval snapshot. */
function usedCitations(job: Job) {
  const used = Array.isArray(job.result?.citations) ? job.result!.citations.filter((id): id is string => typeof id === "string") : [];
  const snapshot = Array.isArray(job.citations) ? job.citations : [];
  const out: Card["citations"] = [];
  const seen: Record<string, true> = {};
  for (const id of used) {
    if (seen[id]) continue;
    seen[id] = true;
    const hit = snapshot.find((c) => c && c.chunk_id === id);
    if (!hit) continue;
    const url = safe(hit.source_url);
    out.push({ chunkId: id, source: safe(hit.source_key) || safe(hit.title) || "已发布知识", version: safe(hit.version), text: safe(hit.body), url: uri(url) && !/^\s*javascript:/i.test(url) ? url : "" });
  }
  return out;
}
/** Full proposal (every after item) plus changes and preserved completed history. */
function comparison(job: Job) {
  const beforeItems = Array.isArray(job.before?.items) ? job.before!.items : [];
  const afterItems = Array.isArray(job.after?.items) ? job.after!.items : [];
  const before = itemMap(beforeItems);
  const after = itemMap(afterItems);
  const changes: Compare[] = [];
  const proposed: Card["proposed"] = [];
  const removed: Card["removed"] = [];
  const preserved: Card["preserved"] = [];
  for (const day of Object.keys(after).sort()) {
    const prior = before[day];
    const changed = prior !== undefined && prior !== after[day];
    if (changed) changes.push({ date: day, before: prior, after: after[day], changed: true });
    proposed.push({ date: day, text: after[day], changed });
  }
  for (const item of beforeItems) {
    const day = isoDate(item?.date);
    if (!day) continue;
    if (completed(item)) { preserved.push({ date: day, text: itemText(item) }); continue; }
    if (!(day in after)) removed.push({ date: day, text: before[day] });
  }
  return { changes, proposed, removed, preserved };
}
function stateLabel(job: Job) {
  const labels: Record<string, string> = { pending: "排队中", processing: "生成中", ready: "待你确认", failed: "生成失败", accepted: "已接受", rejected: "已拒绝" };
  return labels[safe(job.state)] || "状态未知";
}
function card(job: Job, plan?: Plan): Card {
  const state = safe(job.state);
  const rawReason = safe(job.reason) || safe(job.failure_message);
  const evidenceless = job.missing_evidence === true || job.result?.missing_evidence === true;
  return {
    id: safe(job.id),
    kind: job.kind === "adjust" ? "调整建议" : "新计划草稿",
    state,
    stateLabel: stateLabel(job),
    planId: safe(job.plan_id) || safe(plan?.id),
    base: `依据内容 v${Number(job.input_snapshot?.base_content_version ?? 0)} · 日程 v${Number(job.input_snapshot?.base_schedule_version ?? 0)}`,
    reason: rawReason || (isOpen(job) ? "已保存任务，可在稍后刷新查看，不会影响已有计划。" : state === "failed" ? "生成失败，可稍后重试；已有计划与历史记录未改变。" : ""),
    evidenceNotice: evidenceless ? "本次没有可用知识证据，未引用任何来源。" : "",
    actions: state === "ready" && job.decision === "pending",
    ...comparison(job),
    citations: state === "ready" ? usedCitations(job) : [],
  };
}
function jobSignature(input: unknown) { return JSON.stringify(input); }
// Page-level caches for idempotent retries (identical input => identical key).
// Manual draft and AI generation keep SEPARATE slots so interleaved lost
// responses never swap keys across operations.
let pendingManual: { signature: string; key: string } | undefined;
let pendingAi: { signature: string; key: string } | undefined;
let adjustment: { signature: string; key: string } | undefined;
const decisionKeys: Record<string, string> = {};
const confirmations: Record<string, string> = {};
const STORAGE = "schedule:jobs:v1";
const OWNER = STORAGE + ":user";
function ownerSubject(): string {
  try { return String((wx.getStorageSync("session:v2") as { subject_id?: string } | undefined)?.subject_id || ""); } catch { return ""; }
}
function rememberedJob(): string {
  const subject = ownerSubject();
  if (!subject) return "";
  try { return String(wx.getStorageSync(OWNER)) === subject ? String(wx.getStorageSync(STORAGE) || "") : ""; } catch { return ""; }
}
function rememberJob(id: string) {
  const subject = ownerSubject();
  if (!id || !subject) return;
  try { wx.setStorageSync(OWNER, subject); wx.setStorageSync(STORAGE, id); } catch { /* recovery list still covers it */ }
}

Page({
  data: {
    plans: [], entries: [{ date: today(), kind: "train", distance: "", minutes: "" }], name: "", goal: "", editing: "", contentVersion: 0, scheduleVersion: 0,
    loading: false, error: "", notice: "", nextOffset: null,
    ai: false, capabilitiesLoaded: false,
    startDate: today(), endDate: "", availableDates: [], restDates: [], availableInput: "", maxDistance: "", maxMinutes: "", maxConsecutive: "", fullCoverage: true,
    jobs: [], cards: [], focusJob: "", follow: {},
    moreJobs: null, loadingMoreJobs: false,
    feedback: null,
    activePlans: [], selectedPlan: "",
  } as ScheduleData,
  loading: false,
  onLoad(options: Record<string, string | undefined>) {
    const run = safe(options.feedback_run_id || options.run_id);
    const feeling = safe(options.feeling);
    const start = realDate(options.start) ? safe(options.start) : today();
    // No assumed cycle: the end date stays blank until the user picks it.
    this.setData({ feedback: run && FEELINGS[feeling] ? { runId: run, feeling, label: FEELINGS[feeling] } : null, startDate: start, endDate: "" });
    const focus = safe(options.job_id) || rememberedJob();
    if (focus) this.setData({ focusJob: focus });
    VISIBLE.set(this, true);
    void this.init();
  },
  onShow() {
    VISIBLE.set(this, true);
    if (!this.data.capabilitiesLoaded) return;
    void this.load().catch((e: unknown) => { this.setData({ error: this.friendly(e) }); });
    if (this.data.ai) void this.recover().catch((e: unknown) => { this.setData({ error: this.friendly(e) }); });
  },
  onHide() { VISIBLE.set(this, false); this.stopFollow(); },
  onUnload() { VISIBLE.set(this, false); this.stopFollow(); },
  stopFollow() {
    // Covers timers for jobs no longer in the visible list (older pages).
    for (const id of Object.keys(this.data.follow)) this.cancelJob(id);
  },
  cancelJob(id: string) {
    const entry = this.data.follow[id];
    if (!entry) return;
    if (entry.timer) clearTimeout(entry.timer);
    delete this.data.follow[id];
    this.setData({ follow: { ...this.data.follow } });
  },
  async init() {
    try { const f = await features(); this.setData({ ai: f.plan_generation === true, capabilitiesLoaded: true }); }
    catch { this.setData({ ai: false, capabilitiesLoaded: true }); }
    try { await this.load(); } catch (e: unknown) { this.setData({ error: this.friendly(e) }); }
    try { await this.recover(); } catch (e: unknown) { this.setData({ error: this.friendly(e) }); }
  },
  friendly(e: unknown) {
    const text = message(e);
    if (/AUTH|401/.test(text)) return "登录状态已失效，请重新登录后再试。";
    if (/网络不可用/.test(text)) return "网络不可用，已保存的计划与记录仍保留，可稍后刷新。";
    if (/MODULE_NOT_ENABLED/.test(text)) return "该功能暂未开放，仍可人工编辑计划。";
    if (/PLAN_BUDGET_EXHAUSTED/.test(text)) return "今日生成次数或额度已用完，可稍后再试或人工编辑计划。";
    if (/PLAN_GENERATION_UNAVAILABLE/.test(text)) return "计划生成服务暂不可用，可稍后用人工草稿方式编辑。";
    if (/PLAN_VERSION_CONFLICT/.test(text)) return "计划已变化（可能已顺延），请刷新后再生成或确认。";
    if (/HISTORY_DATE_OVERLAP/.test(text)) return "调整时段必须从已结算日期之后开始。";
    if (/FEEDBACK_NOT_EFFECTIVE/.test(text)) return "该跑步记录不能用于调整计划，请选择有效且已反馈的记录。";
    if (/FEEDBACK_REQUIRED/.test(text)) return "请先在结果页提交该次跑步的感受。";
    if (/SUGGESTION_DECIDED/.test(text)) return "该建议已处理，请刷新查看。";
    return text;
  },
  /** Owned active plans shown in a visible selector; never silently picks the first. */
  selectActive(plans: Plan[]) {
    const activePlans = plans.filter((p) => p.status === "active");
    const keep = activePlans.some((p) => p.id === this.data.selectedPlan) ? this.data.selectedPlan : activePlans.length === 1 ? activePlans[0].id : "";
    this.setData({ activePlans, selectedPlan: keep });
  },
  async load(append = false) {
    const response = await request<{ items: Plan[]; next_offset: number | null }>("GET", `/me/personal-plans?limit=50&offset=${append ? this.data.nextOffset || 0 : 0}`);
    const items = (response.items || []).map((plan: Plan) => ({ ...plan, versions: (plan.versions || []).map((version: Version) => ({ ...version, view: this.versionView(version) }) as Version & { view: unknown }) }));
    const plans = append ? [...this.data.plans, ...items] : items;
    this.setData({ plans, nextOffset: response.next_offset });
    this.selectActive(plans);
  },
  more() { void this.load(true).catch((e: unknown) => { this.setData({ error: this.friendly(e) }); }); },
  selectPlan(e: WechatMiniprogram.PickerChange) {
    const index = Number(e.detail.value);
    const plan = this.data.activePlans[index];
    if (plan) this.setData({ selectedPlan: plan.id, error: "" });
  },
  pickPlan(e: WechatMiniprogram.TouchEvent) {
    const id = safe(e.currentTarget.dataset.id);
    if (this.data.activePlans.some((p) => p.id === id)) this.setData({ selectedPlan: id, error: "" });
  },
  /** One owner-scoped job page for a given offset. */
  async jobsPage(offset: number) {
    const page: { items: Job[]; next_offset: number | null } = await request("GET", `/me/assistant-jobs?limit=${JOB_PAGE}&offset=${offset}`);
    return { items: Array.isArray(page.items) ? page.items : [], next: typeof page.next_offset === "number" ? page.next_offset : null };
  },
  /**
   * Server-owned job recovery across reloads: all states, owner scoped.
   * Only the FIRST page is automatic; older pages stay reachable through the
   * explicit `nextJobs` control. A persisted focus job that is not on the
   * first page is fetched directly (bounded).
   */
  async recover() {
    if (!this.data.ai) return;
    const first = await this.jobsPage(0);
    let items = first.items;
    const focus = this.data.focusJob;
    if (focus && !items.some((j) => safe(j?.id) === focus)) {
      try {
        const job = await request<Job>("GET", `/me/assistant-jobs/${encodeURIComponent(focus)}`);
        if (job && safe(job.id)) items = [...items, { ...job, kind: job.kind || "generate", decision: job.decision || "pending" }];
      } catch (e: unknown) {
        // Gone/inaccessible job: the list remains the source of truth.
        if (!/404|NOT_FOUND/.test(message(e))) throw e;
      }
    }
    items.sort((a, b) => Date.parse(safe(b.created_at)) - Date.parse(safe(a.created_at)));
    if (!this.data.focusJob) {
      const active = items.find(isOpen);
      if (active) this.setData({ focusJob: active.id });
    }
    this.setData({ jobs: items, cards: this.cardsOf(items), moreJobs: first.next });
    if (seen(this)) this.follow();
  },
  /** Explicit bounded paging over older job history (user initiated, no auto-fetch). */
  async nextJobs() {
    const offset = this.data.moreJobs;
    if (offset === null || offset === undefined || this.data.loadingMoreJobs) return null;
    this.setData({ loadingMoreJobs: true, error: "" });
    try {
      const page = await this.jobsPage(offset);
      const known: Record<string, true> = {};
      for (const job of this.data.jobs) known[safe(job.id)] = true;
      const items = [...this.data.jobs, ...page.items.filter((job) => !known[safe(job.id)])];
      items.sort((a, b) => Date.parse(safe(b.created_at)) - Date.parse(safe(a.created_at)));
      if (!seen(this)) return null;
      this.setData({ jobs: items, cards: this.cardsOf(items), moreJobs: page.next });
      return page.next;
    } catch (e: unknown) {
      if (seen(this)) this.setData({ error: this.friendly(e) });
      return null;
    } finally {
      this.setData({ loadingMoreJobs: false });
    }
  },
  cardsOf(jobs: Job[]) {
    const plan = (id: string | null) => this.data.plans.find((p) => p.id === id);
    return jobs.map((job) => card(job, plan(job.plan_id)));
  },
  /**
   * Per-job bounded polling. Attempt counter lives in `follow[id].attempts`
   * and is independent of the timer handle; at most POLL_MAX GETs are issued.
   * Late responses on a hidden/unloaded page never (re)schedule timers.
   */
  follow() {
    if (!seen(this)) return;
    for (const job of this.data.jobs) {
      if (!isOpen(job)) { this.cancelJob(job.id); continue; }
      const entry = this.data.follow[job.id];
      if (entry) {
        if (entry.timer) continue;
        if (entry.attempts >= POLL_MAX) continue;
      }
      this.schedule(job.id);
    }
  },
  schedule(id: string) {
    const prev = this.data.follow[id];
    const attempts = prev ? prev.attempts : 0;
    if (attempts >= POLL_MAX) return;
    const at = Date.now();
    const timer = setTimeout(() => { void this.poll(id); }, Math.min(3000 + attempts * 500, 15000));
    this.data.follow[id] = { at, attempts, timer };
    this.setData({ follow: { ...this.data.follow } });
  },
  async poll(id: string) {
    const entry = this.data.follow[id];
    if (!entry || !seen(this)) { this.cancelJob(id); return; }
    const attempts = entry.attempts + 1;
    if (attempts > POLL_MAX) { this.cancelJob(id); return; }
    if (entry.timer) clearTimeout(entry.timer);
    this.data.follow[id] = { at: Date.now(), attempts };
    this.setData({ follow: { ...this.data.follow } });
    if (attempts >= POLL_MAX) this.setData({ notice: "已自动刷新 30 次仍未完成，可稍后点“刷新全部任务”手动查看。" });
    await this.refreshJob(id, true);
  },
  mergeJob(job: Job) {
    const jobs = this.data.jobs.filter((j) => j.id !== job.id);
    return [job, ...jobs].sort((a, b) => Date.parse(safe(b.created_at)) - Date.parse(safe(a.created_at)));
  },
  async refreshJob(id: string, quiet = false) {
    if (!quiet) this.setData({ error: "", notice: "" });
    try {
      const job = await request<Job>("GET", `/me/assistant-jobs/${id}`);
      // A response landing after hide/unload must not restart polling nor
      // overwrite the view; the server list recovers it on return.
      if (!seen(this)) return;
      if (quiet && !this.data.follow[id] && !this.data.jobs.some((j) => j.id === id)) return;
      const jobs = this.mergeJob({ ...job, kind: job.kind || "generate", decision: job.decision || "pending" });
      this.setData({ jobs, cards: this.cardsOf(jobs), focusJob: id, notice: quiet ? this.data.notice : `任务状态：${stateLabel(job)}` });
      if (isOpen(job)) this.follow();
      else this.cancelJob(id);
    } catch (e: unknown) {
      // Late failure after hide/unload must not surface stale errors.
      if (!seen(this)) return;
      if (quiet) this.cancelJob(id);
      else this.setData({ error: this.friendly(e) });
    }
  },
  /** Real refresh of plans and jobs; both are awaited and the first error is rethrown. */
  async refreshAll() {
    const outcome = <T>(p: Promise<T>) => p.then((value) => ({ ok: true as const, value }), (error: unknown) => ({ ok: false as const, error }));
    const [plans, jobs] = await Promise.all([outcome(this.load()), outcome(this.recover())]);
    if (!plans.ok) throw plans.error;
    if (!jobs.ok) throw jobs.error;
  },
  refreshJobs() {
    this.setData({ notice: "" });
    void this.recover().catch((e: unknown) => { this.setData({ error: this.friendly(e) }); });
  },
  refreshJobButton(e: WechatMiniprogram.TouchEvent) {
    const id = safe(e.currentTarget.dataset.id);
    this.data.follow[id] = { at: Date.now(), attempts: 0 };
    void this.refreshJob(id);
  },
  input(e: WechatMiniprogram.Input) { this.setData({ [e.currentTarget.dataset.field]: e.detail.value }); },
  toggle(e: WechatMiniprogram.SwitchChange) { this.setData({ [e.currentTarget.dataset.field]: !!e.detail.value }); },
  pickDate(e: WechatMiniprogram.PickerChange) {
    const field = e.currentTarget.dataset.field;
    const value = String(e.detail.value);
    if (field === "startDate") {
      if (!realDate(value)) { this.setData({ error: "开始日期无效" }); return; }
      const endDate = this.data.endDate && this.data.endDate < value ? "" : this.data.endDate;
      this.setData({ startDate: value, endDate, error: "", availableDates: this.data.availableDates.filter((d) => d >= value && (!endDate || d <= endDate)), restDates: this.data.restDates.filter((d) => d >= value && (!endDate || d <= endDate)) });
      return;
    }
    if (field === "endDate") {
      if (!realDate(value)) { this.setData({ error: "结束日期无效" }); return; }
      if (value < this.data.startDate) { this.setData({ error: "结束日期不能早于开始日期" }); return; }
      const span = Math.round((Date.parse(value) - Date.parse(this.data.startDate)) / 86400000) + 1;
      if (span > 366) { this.setData({ error: "计划区间最长 366 天" }); return; }
      this.setData({ endDate: value, error: "", availableDates: this.data.availableDates.filter((d) => d <= value), restDates: this.data.restDates.filter((d) => d <= value) });
    }
  },
  addAvailable(e: WechatMiniprogram.PickerChange) {
    const day = String(e.detail.value);
    if (!realDate(day)) { this.setData({ error: "请选择有效的可用日期" }); return; }
    if (!realDate(this.data.endDate)) { this.setData({ error: "请先选择有效的结束日期，再选择可用训练日期" }); return; }
    if (day < this.data.startDate || day > this.data.endDate) { this.setData({ error: "可用日期必须在起止区间内" }); return; }
    if (this.data.restDates.includes(day)) { this.setData({ error: "该日期已是休息日" }); return; }
    if (this.data.availableDates.includes(day)) return;
    this.setData({ availableDates: [...this.data.availableDates, day].sort(), error: "" });
  },
  addTypedDate() {
    const day = this.data.availableInput.trim();
    if (!realDate(day)) { this.setData({ error: "请输入有效的 YYYY-MM-DD 日期" }); return; }
    if (!realDate(this.data.endDate)) { this.setData({ error: "请先选择有效的结束日期" }); return; }
    this.setData({ availableInput: "" });
    this.addAvailable({ detail: { value: day } } as WechatMiniprogram.PickerChange);
  },
  addRest(e: WechatMiniprogram.PickerChange) {
    const day = String(e.detail.value);
    if (!realDate(day)) { this.setData({ error: "请选择有效的休息日" }); return; }
    if (!realDate(this.data.endDate)) { this.setData({ error: "请先选择有效的结束日期" }); return; }
    if (day < this.data.startDate || day > this.data.endDate) { this.setData({ error: "休息日必须在起止区间内" }); return; }
    if (this.data.restDates.includes(day)) return;
    if (this.data.availableDates.includes(day)) { this.setData({ error: "该日期已是可用训练日" }); return; }
    this.setData({ restDates: [...this.data.restDates, day].sort(), error: "" });
  },
  removeDate(e: WechatMiniprogram.TouchEvent) {
    const field = e.currentTarget.dataset.field === "restDates" ? "restDates" : "availableDates";
    const day = e.currentTarget.dataset.day;
    this.setData({ [field]: this.data[field].filter((d) => d !== day) });
  },
  /** Explicit full-coverage convenience: every in-interval day except chosen rest days. */
  fillInterval() {
    const { startDate, endDate } = this.data;
    if (!realDate(startDate) || !realDate(endDate)) { this.setData({ error: "请先选择有效的开始和结束日期" }); return; }
    if (startDate > endDate) { this.setData({ error: "开始日期不能晚于结束日期" }); return; }
    const span = Math.round((Date.parse(endDate) - Date.parse(startDate)) / 86400000) + 1;
    if (span > 366) { this.setData({ error: "计划区间最长 366 天" }); return; }
    const out: string[] = [];
    for (let day = startDate, guard = 0; day <= endDate && guard < 366; guard++, day = shift(day, 1)) {
      if (!this.data.restDates.includes(day)) out.push(day);
    }
    this.setData({ availableDates: out, error: "" });
  },
  entryInput(e: WechatMiniprogram.Input) {
    const entries = [...this.data.entries];
    const index = Number(e.currentTarget.dataset.index);
    entries[index] = { ...entries[index], [e.currentTarget.dataset.field]: e.detail.value };
    this.setData({ entries });
  },
  add(e: WechatMiniprogram.TouchEvent) {
    this.setData({ entries: [...this.data.entries, { date: this.data.entries[this.data.entries.length - 1]?.date || today(), kind: e.currentTarget.dataset.kind === "rest" ? "rest" : "train", distance: "", minutes: "" }] });
  },
  remove(e: WechatMiniprogram.TouchEvent) {
    this.setData({ entries: this.data.entries.filter((_, i) => i !== Number(e.currentTarget.dataset.index)) });
  },
  reset() {
    pendingManual = undefined;
    this.setData({ name: "", goal: "", editing: "", contentVersion: 0, scheduleVersion: 0, entries: [{ date: today(), kind: "train", distance: "", minutes: "" }] });
  },
  edit(e: WechatMiniprogram.TouchEvent) {
    const plan = this.data.plans.find((p) => p.id === e.currentTarget.dataset.id);
    if (!plan) return;
    const current = plan.versions.find((v) => v.version === plan.content_version);
    pendingManual = undefined; adjustment = undefined;
    this.setData({ editing: plan.id, name: plan.name, goal: current?.goal || (plan as { goal?: string }).goal || "", contentVersion: plan.content_version, scheduleVersion: plan.schedule_version, entries: plan.items.map((i) => ({ date: i.date, kind: i.kind, distance: i.target?.distance_m ? String(i.target.distance_m) : "", minutes: i.target?.duration_s ? String(i.target.duration_s / 60) : "" })) });
  },
  async save() {
    if (this.data.loading) return;
    this.setData({ loading: true, error: "", notice: "" });
    try {
      if (!this.data.name.trim() || !this.data.goal.trim()) throw new Error("请填写名称和长期目标");
      const items = this.data.entries.map((e) => {
        const distance = e.distance.trim() ? Number(e.distance) : null;
        const duration = e.minutes.trim() ? Number(e.minutes) * 60 : null;
        if (e.kind === "train" && ((!distance && !duration) || (distance !== null && (!Number.isFinite(distance) || distance <= 0)) || (duration !== null && (!Number.isInteger(duration) || duration < 60)))) throw new Error("训练项请填写有效的距离或时长，时长至少一分钟");
        return { date: e.date, kind: e.kind, target: e.kind === "train" ? { distance_m: distance, duration_s: duration } : null };
      });
      const body = { name: this.data.name.trim(), goal: this.data.goal.trim(), plan_id: this.data.editing || null, expected_content_version: this.data.contentVersion, expected_schedule_version: this.data.scheduleVersion, items };
      const signature = jobSignature(body);
      if (pendingManual?.signature !== signature) pendingManual = { signature, key: uuid() };
      await request("POST", "/me/personal-plans/drafts", { ...body, request_key: pendingManual!.key });
      pendingManual = undefined;
      await this.load();
      this.setData({ notice: "草稿已保存，确认后才成为正式计划。" });
    } catch (e: unknown) { this.setData({ error: this.friendly(e) }); }
    finally { this.setData({ loading: false }); }
  },
  async confirm(e: WechatMiniprogram.TouchEvent) {
    if (this.data.loading) return;
    const plan = this.data.plans.find((p) => p.id === e.currentTarget.dataset.plan);
    const version = plan?.versions.find((v) => v.id === e.currentTarget.dataset.version);
    if (!plan || !version) return;
    // AI drafts are decided only through their job; rejected/accepted ones
    // must never become confirmable from the generic version list.
    if (version.source === "ai_generated" || this.data.jobs.some((j) => j.draft_version_id === version.id)) {
      this.setData({ error: "AI 生成的草稿只能通过对应任务的接受/拒绝按钮处理，请刷新任务状态。" });
      return;
    }
    const yes = await this.ask("确认这份日程？", "确认后成为正式计划。旧版本会保留；已顺延时过期草稿不能覆盖最新日程。");
    if (!yes) return;
    await this.decide(`CONFIRM:${version.id}`, () => {
      confirmations[version.id] ||= uuid();
      return request("POST", `/me/personal-plans/${plan.id}/versions/${version.id}:confirm`, { expected_content_version: version.based_content_version, expected_schedule_version: version.based_schedule_version, request_key: confirmations[version.id] });
    }, "已确认正式日程。", "PLAN_VERSION_CONFLICT");
  },
  ask(title: string, content: string) {
    return new Promise<boolean>((resolve) => wx.showModal({ title, content, success: (r) => resolve(!!r.confirm), fail: () => resolve(false) }));
  },
  /** Busy lock is shared by modals and in-flight decisions (accept vs reject race). */
  async decide(tag: string, call: () => Promise<unknown>, notice: string, retryTag?: string): Promise<void> {
    if (this.data.loading) return;
    this.setData({ loading: true, error: "", notice: "" });
    try {
      await call();
      delete decisionKeys[tag];
      try { await this.refreshAll(); } catch (e: unknown) {
        this.setData({ error: "已处理，但刷新失败，请稍后手动刷新：" + this.friendly(e) });
      }
      this.setData({ notice });
    } catch (e: unknown) {
      const text = message(e);
      if (retryTag && text.includes(retryTag)) {
        // Stale base: drop the retry key, refresh server state, never resubmit blindly.
        delete decisionKeys[tag];
        this.setData({ error: this.friendly(e) + "已为你刷新最新计划，请重新查看后再决定。" });
        try { await this.refreshAll(); } catch { /* keep the original conflict message */ }
      } else this.setData({ error: this.friendly(e) });
    } finally { this.setData({ loading: false }); }
  },
  /** Validated explicit constraints; no assumed training policy. */
  constraints() {
    const { startDate, endDate, availableDates, restDates, fullCoverage } = this.data;
    if (!realDate(startDate)) throw new Error("请选择有效的开始日期");
    if (!realDate(endDate)) throw new Error("请选择结束日期");
    if (startDate > endDate) throw new Error("开始日期不能晚于结束日期");
    const span = Math.round((Date.parse(endDate) - Date.parse(startDate)) / 86400000) + 1;
    if (span > 366) throw new Error("计划区间最长 366 天");
    if (availableDates.some((d) => !realDate(d))) throw new Error("可用训练日期必须是有效的日历日期");
    if (availableDates.some((d) => d < startDate || d > endDate)) throw new Error("可用训练日期必须位于起止区间内");
    const available = [...new Set(availableDates)].sort();
    if (!available.length) throw new Error("请至少选择一个可用训练日期");
    const rest = [...new Set(restDates)];
    if (rest.some((d) => !realDate(d) || d < startDate || d > endDate)) throw new Error("休息日必须是区间内的有效日期");
    if (rest.some((d) => available.includes(d))) throw new Error("同一天不能既是可用训练日又是休息日");
    const positive = (value: string, label: string) => {
      if (!value.trim()) throw new Error(`请填写${label}`);
      const n = Number(value);
      if (!Number.isFinite(n) || n <= 0) throw new Error(`${label}必须是正数`);
      return n;
    };
    const maxDistance = positive(this.data.maxDistance, "单次距离上限");
    const minutes = positive(this.data.maxMinutes, "单次时长上限");
    const duration = minutes * 60;
    if (!Number.isInteger(duration) || duration < 60) throw new Error("单次时长上限至少 1 分钟");
    const consecutive = positive(this.data.maxConsecutive, "连续训练天数上限");
    if (!Number.isInteger(consecutive)) throw new Error("连续训练天数上限必须是整数");
    return { start_date: startDate, end_date: endDate, allowed_training_dates: available, rest_dates: rest.sort(), max_session_distance_m: maxDistance, max_session_duration_s: duration, max_consecutive_training_days: consecutive, require_full_coverage: fullCoverage === true };
  },
  /** Collapse a historical version into per-day groups so long spans stay renderable. */
  versionView(version: Version) {
    type Group = { date: string; count: number; items: Item[] };
    const view: Group[] = [];
    let lastDate = "", lastGroup: Group | null = null;
    for (const entry of version.items || []) {
      const raw = entry as Item & { original_date?: unknown };
      const day = isoDate(raw.original_date) || isoDate(raw.date);
      if (!lastGroup || day !== lastDate) { lastGroup = { date: day, count: 0, items: [] }; view.push(lastGroup); lastDate = day; }
      lastGroup.count += 1;
      if (lastGroup.count <= 40) lastGroup.items.push(entry);
    }
    return view.map((group) => ({ ...group, hidden: Math.max(0, group.count - group.items.length) }));
  },
  async generate() {
    if (this.data.loading) return;
    if (!this.data.ai) { this.setData({ error: "AI 生成暂未开放，可继续人工填写草稿。" }); return; }
    let body: unknown;
    try {
      if (!this.data.name.trim() || !this.data.goal.trim()) throw new Error("请填写计划名称和长期目标");
      body = { name: this.data.name.trim(), goal: this.data.goal.trim(), constraints: this.constraints() };
    } catch (e: unknown) { this.setData({ error: message(e) }); return; }
    await this.enqueue("generate", body, (key) => ({ ...(body as object), request_key: key }), "已提交计划生成任务，可稍后刷新查看；不会替换已有计划。");
  },
  async adjust() {
    if (this.data.loading) return;
    if (!this.data.ai) { this.setData({ error: "AI 调整暂未开放。" }); return; }
    let body: unknown;
    try {
      const feedback = this.data.feedback;
      if (!feedback || !FEELINGS[feedback.feeling]) throw new Error("请先在结果页保存本次感受，再“据此调整计划”");
      const plan = this.data.activePlans.find((p) => p.id === this.data.selectedPlan);
      if (!plan) throw new Error(this.data.activePlans.length ? "请选择要调整的正式计划" : "没有可调整的正式计划，请先生成或确认一份计划");
      const current = plan.versions.find((v) => v.version === plan.content_version);
      const planGoal = safe(plan.goal) || safe(current?.goal);
      body = { planId: plan.id, name: this.data.name.trim() || plan.name, goal: this.data.goal.trim() || planGoal, constraints: this.constraints(), contentVersion: plan.content_version, scheduleVersion: plan.schedule_version, feedbackRunId: feedback.runId };
    } catch (e: unknown) { this.setData({ error: message(e) }); return; }
    const input = body as any;
    await this.enqueue("adjust", body, (key) => ({ name: input.name, goal: input.goal, constraints: input.constraints, expected_content_version: input.contentVersion, expected_schedule_version: input.scheduleVersion, feedback_run_id: input.feedbackRunId, request_key: key }), "已提交调整建议生成任务；接受前不会改变现有计划。", `/me/personal-plans/${input.planId}/adjustments`);
  },
  async enqueue(kind: "generate" | "adjust", body: unknown, build: (key: string) => unknown, notice: string, path = "/me/personal-plans:generate") {
    const signature = jobSignature(body);
    const cache = kind === "generate" ? pendingAi : adjustment;
    const key = cache && cache.signature === signature ? cache.key : uuid();
    const next = { signature, key };
    if (kind === "generate") pendingAi = next; else adjustment = next;
    this.setData({ loading: true, error: "", notice: "" });
    try {
      // 202 returns a persisted job; no model result is waited on here.
      const job = await request<{ job_id: string; state: string; plan_id?: string | null }>("POST", path, build(key));
      if (kind === "generate") pendingAi = undefined; else adjustment = undefined;
      const id = safe(job?.job_id);
      if (id) { this.setData({ focusJob: id }); rememberJob(id); }
      if (id) this.setData({ jobs: this.mergeJob({ id, kind, state: safe(job.state, "pending"), decision: "pending", plan_id: safe(job.plan_id) || null, draft_version_id: null, created_at: new Date().toISOString() }) });
      this.setData({ cards: this.cardsOf(this.data.jobs), notice });
      if (id && seen(this)) this.follow();
    } catch (e: unknown) { this.setData({ error: this.friendly(e) }); }
    finally { this.setData({ loading: false }); }
  },
  async decideJob(e: WechatMiniprogram.TouchEvent, accept: boolean): Promise<void> {
    if (this.data.loading) return;
    const id = safe(e.currentTarget.dataset.id);
    const job = this.data.jobs.find((j) => j.id === id);
    if (!job || job.state !== "ready" || job.decision !== "pending") return;
    this.setData({ loading: true });
    const yes = await this.ask(accept ? "接受这份建议？" : "保留原计划？", accept ? "接受后会成为正式计划；若计划已顺延或内容已变化，将提示刷新而不会覆盖。" : "拒绝只关闭该建议，现有计划与历史记录不会改变。");
    this.setData({ loading: false });
    if (!yes) return;
    // Strictly the versions saved with the job (input_snapshot), never live plan counters.
    const content = Number(job.input_snapshot?.base_content_version ?? 0);
    const schedule = Number(job.input_snapshot?.base_schedule_version ?? 0);
    const tag = `${accept ? "ACCEPT" : "REJECT"}:${id}`;
    decisionKeys[tag] ||= uuid();
    const body = { expected_content_version: content, expected_schedule_version: schedule, request_key: decisionKeys[tag] };
    if (accept && job.kind === "generate") {
      const planId = safe(job.plan_id);
      const versionId = safe(job.draft_version_id) || safe(job.result?.version_id);
      if (!planId || !versionId) { this.setData({ error: "任务数据不完整，请刷新任务后再试。" }); return; }
      await this.decide(tag, () => request("POST", `/me/personal-plans/${planId}/confirm`, { draft_version_id: versionId, ...body }), "已确认正式计划。", "PLAN_VERSION_CONFLICT");
      return;
    }
    const path = `/me/plan-adjustments/${id}/${accept ? "accept" : "reject"}`;
    await this.decide(tag, () => request("POST", path, body), accept ? "已接受调整建议。" : "已拒绝该建议，原计划未改变。", accept ? "PLAN_VERSION_CONFLICT" : undefined);
  },
  accept(e: WechatMiniprogram.TouchEvent) { return this.decideJob(e, true); },
  reject(e: WechatMiniprogram.TouchEvent) { return this.decideJob(e, false); },
});
