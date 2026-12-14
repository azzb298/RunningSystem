import { features, BASE_FEATURES } from "../../services/features";
import {
  buildDailyFortuneView,
  emptyDailyFortuneView,
  DailyFeed,
} from "../../services/daily-fortune";
import {
  request,
  login,
  session,
  message,
  toast,
  cachedCatalog,
} from "../../services/api";
import { beginRun, current, clearFinished } from "../../services/runtime";
import { Target, LapConfig, ServerRun } from "../../services/types";
type DailyFortuneData = {
  business_date: string;
  as_of: string;
  weather: DailyFeed;
  air_quality: DailyFeed;
  venue: {
    status: string;
    as_of: string | null;
    name: string | null;
    opening_status: string;
    is_demo: boolean;
  };
  goals: {
    status: string;
    as_of: string | null;
    items: Array<{ name: string; target?: { distance_m?: number; duration_s?: number; min_pace_s_per_km?: number; max_pace_s_per_km?: number } }>;
  };
  advice: { status: string; as_of: string | null; text: string | null };
};
type Venue = {
  id: string;
  name: string;
  opening_status: string;
  is_demo: boolean;
  lap_config?: LapConfig;
  notices: Array<{ message: string }>;
  display_name?: string;
  display_status?: string;
};
type Plan = {
  id: string;
  name: string;
  target?: Target;
  personal_plan_item_id?: string;
  schedule_version?: number;
  latest_version?: {
    id: string;
    version: number;
    rules: Target & { min_distance_m: number; min_laps: number };
  };
};
type Advice = {
  input_hash: string;
  source: string;
  is_mock: boolean;
  status: string;
  valid_until: string;
  recommendation: {
    headline: string;
    body: string;
    venue_id?: string;
    target?: Target;
  personal_plan_item_id?: string;
  schedule_version?: number;
  };
  reasons: string[];
};
let heatGeneration = 0;
// Daily fortune is an independent, collapsible panel: requests are fire-and-forget
// and every response is validated against the generation that produced it.
let fortuneGeneration = 0;
Page({
  data: {
    features: { ...BASE_FEATURES },
    petRefreshKey: 0,
    petSheetOpen: false,
    loading: false,
    error: "",
    logged: false,
    mock: false,
    mode: "free",
    modes: ["自由跑", "自定计划", "校园计划"],
    modeHints: ["自由记录距离与时间，不计入校园成绩。", "按自己设定的目标跑，不计入校园成绩。", "按学校规则判定是否计入校园成绩。"],
    modeIndex: 0,
    venues: [] as Venue[],
    venueIndex: 0,
    venueNames: ["不选场地"],
    personalItems: [] as Plan[],
    personalNames: ["不关联个人计划"],
    personalIndex: 0,
    plans: [] as Plan[],
    planIndex: 0,
    planNames: ["请选择"],
    advice: null as Advice | null,
    fortune: "",
    fortuneLoading: false,
    heat: "样本热度暂未获取",
    heatUpdated: "",
    active: false,
    remoteActive: null as ServerRun | null,
    selfIndex: 0,
    selfOptions: ["状态正常", "有些疲劳", "身体不适"],
    summary: "自由记录，校园成绩不计入",
    dailyFortuneOpen: false,
    dailyFortuneLoading: false,
    dailyFortuneError: "",
    dailyFortune: emptyDailyFortuneView(),
  },
  onHide() {
    this.cancelDailyFortune();
  },
  onUnload() {
    this.cancelDailyFortune();
  },
  onShow() {
    try {
      clearFinished();
      this.setData({
        active: !!current(),
        logged: !!session(),
        mock: session()?.mock || false,
      });
      void this.load();
      void this.checkRemote();
    } catch (error) {
      this.setData({
        error: message(error),
        active: true,
        logged: !!session(),
      });
    }
  },
  async load() {
    // Invalidate any in-flight fortune request: a reload means the old answer is stale.
    fortuneGeneration++;
    this.setData({
      loading: true,
      error: "",
      advice: null,
      dailyFortune: emptyDailyFortuneView(),
      dailyFortuneError: "",
      dailyFortuneLoading: false,
    });
    try {
      const enabled = await features();
      this.setData({ features: enabled, petRefreshKey: this.data.petRefreshKey + 1, modes: enabled.plans ? ["自由跑", "个人计划", "校园跑"] : ["自由跑"] });
      const catalog = await cachedCatalog<{ items: Venue[] }>(
          "/venues?limit=100",
        ),
        venues = catalog.value;
      if (catalog.offline)
        this.setData({
          error:
            "正在使用 24 小时内的离线目录；开放状态可能变化，请现场确认。校园模式必须在线创建。",
        });
      const saved = wx.getStorageSync("selection:v2") || {};
      const index = Math.max(
        0,
        venues.items.findIndex((v) => v.id === saved.venueId) + 1,
      );
      const items = venues.items.map((v) => ({
        ...v,
        display_name: v.is_demo
          ? v.name.replace(/^DEMO\s*[·•]?\s*/i, "").replace(/（非真实开放信息）/g, "").trim() || v.name
          : v.name,
        display_status: v.opening_status === "open" ? "开放" : v.opening_status === "closed" ? "已关闭" : "开放情况待确认",
      }));
      this.setData({
        venues: items,
        venueNames: [
          "不选场地",
          ...items.map(
            (v) =>
              v.display_name + (v.is_demo ? "（DEMO）" : "") + " · " + v.display_status,
          ),
        ],
        venueIndex: index,
      });
      if (session()) {
        const mode = enabled.plans && ["free", "custom", "campus"].includes(saved.mode) ? saved.mode : "free";
        this.setData({
          mode,
          modeIndex: ["free", "custom", "campus"].indexOf(mode),
        });
        // Deliberately not awaited: fortune runs exactly once per load, after
        // capabilities and the saved venue are known, and never blocks plans.
        void this.loadDailyFortune();
        await this.loadPlans();
        if (enabled.fortune) {
        const f = await request<{ result: Advice | null }>(
          "GET",
          "/fortune/today",
        );
        this.setData({ fortune: f.result?.recommendation.headline || "" });
        }
      }
      await this.refreshHeat();
    } catch (e) {
      this.setData({ error: message(e), logged: !!session() });
    } finally {
      this.setData({ loading: false });
    }
  },
  async signIn() {
    try {
      await login();
      this.setData({ logged: true, mock: session()?.mock || false });
      await this.load();
      await this.checkRemote();
      wx.navigateTo({ url: "/pages/profile/index" });
    } catch (e) {
      toast(e);
    }
  },
  async checkRemote() {
    if (!session()) { this.setData({ remoteActive: null }); return; }
    try {
      const result = await request<{ run: ServerRun | null }>("GET", "/runs/active");
      const local = current()?.journal.meta;
      const remote = result.run;
      this.setData({ remoteActive: remote && remote.id !== local?.remoteId && remote.client_uuid !== local?.id ? remote : null });
    } catch { /* Offline local recovery remains available. */ }
  },
  async abandonRemote() {
    const remote = this.data.remoteActive;
    if (!remote) return;
    const confirmed = await new Promise<boolean>(resolve => wx.showModal({
      title: "放弃这条未完成记录？",
      content: "本机没有对应缓存，无法恢复未上传的轨迹。确认后结束此会话，已上传的数据仍保留在历史中，不计入有效统计。若在另一台设备记录，请先在原设备结束或同步。",
      success: r => resolve(r.confirm), fail: () => resolve(false),
    }));
    if (!confirmed) return;
    try {
      await request("POST", `/runs/${remote.id}/abandon`, { reason: "用户确认本机无缓存，放弃继续记录" });
      await this.checkRemote();
    } catch (e) { this.setData({ error: message(e) }); }
  },
  async loadPlans() {
    const mode = this.data.mode;
    let plans: Plan[] = [];
    if (mode !== "free") {
      const r = await cachedCatalog<{ items: Plan[] }>(
        mode === "custom" ? (this.data.features.personal_plans ? "/me/personal-plan-items?limit=100" : "/me/plans?limit=100") : "/campus-plans?limit=100",
      );
      plans = r.value.items;
      if (r.offline)
        this.setData({
          error:
            "当前使用离线计划缓存；校园模式必须在线创建，修改计划后请联网刷新。",
        });
    }
    const personal = mode === "campus" && this.data.features.personal_plans
      ? (await request<{ items: Plan[] }>("GET", "/me/personal-plan-items?limit=100")).items : [];
    this.setData({ personalItems: personal, personalNames: ["不关联个人计划", ...personal.map(p => p.name)], personalIndex: 0 });
    const saved = wx.getStorageSync("selection:v2") || {};
    const index = Math.max(
      0,
      plans.findIndex((p) => p.id === saved.planId),
    );
    this.setData({
      plans,
      planIndex: index,
      planNames: plans.length
        ? plans.map(
            (p) =>
              p.name +
              (p.latest_version ? " · v" + p.latest_version.version : ""),
          )
        : ["暂无计划，请先设置"],
    });
    this.save();
    this.summarize();
  },
  save() {
    wx.setStorageSync("selection:v2", {
      mode: this.data.mode,
      venueId: this.data.venues[this.data.venueIndex - 1]?.id,
      planId: this.data.plans[this.data.planIndex]?.id,
    });
  },
  summarize() {
    const p = this.data.plans[this.data.planIndex],
      r = p?.latest_version?.rules,
      t = p?.target;
    this.setData({
      summary:
        this.data.mode === "campus"
          ? r
            ? `校园硬规则：至少 ${r.min_distance_m} 米、${r.min_laps} 圈；时段、配速、每日上限按发布版本判定。`
            : "请选择本校已发布计划"
          : this.data.mode === "custom"
            ? t
              ? `自定目标：${t.distance_m || "—"} 米 / ${t.duration_s || "—"} 秒，配速 ${t.min_pace_s_per_km || "—"}～${t.max_pace_s_per_km || "—"} 秒/公里`
              : "请先创建自定计划"
            : "自由记录，校园成绩不计入",
    });
  },
  async modeChange(e: WechatMiniprogram.TouchEvent) {
    const index = Number(e.currentTarget.dataset.index);
    if (!this.data.features.plans && index !== 0) return;
    if (!Number.isInteger(index) || index < 0 || index >= this.data.modes.length || this.data.loading || index === this.data.modeIndex) return;
    this.setData({
      mode: ["free", "custom", "campus"][index],
      modeIndex: index,
      advice: null,
      loading: true,
      plans: [],
      planNames: ["正在加载计划…"],
      planIndex: 0,
      summary: "",
    });
    try {
      await this.loadPlans();
    } catch (e) {
      this.setData({ planNames: ["计划加载失败，请重新选择"] });
      toast(e);
    } finally {
      this.setData({ loading: false });
    }
  },
  async venueChange(e: WechatMiniprogram.PickerChange) {
    this.setData({ venueIndex: Number(e.detail.value), advice: null });
    this.save();
    void this.loadDailyFortune();
    await this.refreshHeat();
  },
  planChange(e: WechatMiniprogram.PickerChange) {
    this.setData({ planIndex: Number(e.detail.value), advice: null });
    this.save();
    this.summarize();
  },
  selfChange(e: WechatMiniprogram.PickerChange) {
    this.setData({ selfIndex: Number(e.detail.value), advice: null });
  },
  async refreshHeat() {
    const generation = ++heatGeneration;
    this.setData({ advice: null });
    const v = this.data.venues[this.data.venueIndex - 1];
    if (!v) {
      this.setData({ heat: "选择场地后可查看活跃跑者样本。", heatUpdated: "" });
      return;
    }
    try {
      const h = await request<{
        active_sample_count: number;
        sample_status: string;
        as_of: string;
      }>("GET", `/venues/${v.id}/heat`);
      if (generation !== heatGeneration) return;
      // Format only the presentation; the sample count never becomes a crowd estimate.
      const time = new Date(h.as_of);
      this.setData({
        heat: h.active_sample_count > 0
          ? `近期活跃跑者样本 ${h.active_sample_count} 人，不代表操场总人数。`
          : "暂无活跃跑者样本，无法判断拥挤程度。",
        heatUpdated: Number.isNaN(time.getTime()) ? "" : `更新于 ${String(time.getHours()).padStart(2, "0")}:${String(time.getMinutes()).padStart(2, "0")}`,
      });
    } catch {
      if (generation !== heatGeneration) return;
      this.setData({ heat: "样本暂不可用，不能据此判断无人。", heatUpdated: "" });
    }
  },
  async advice() {
    try {
      this.setData({ loading: true, error: "" });
      const p = this.data.plans[this.data.planIndex];
      this.setData({
        advice: await request<Advice>("POST", "/assistant/pre-run", {
          mode: this.data.mode,
          venue_id: this.data.venues[this.data.venueIndex - 1]?.id,
          user_plan_id: this.data.mode === "custom" ? p?.id : undefined,
          plan_version_id:
            this.data.mode === "campus" ? p?.latest_version?.id : undefined,
          self_assessment: ["normal", "tired", "unwell"][this.data.selfIndex],
        }),
      });
    } catch (e) {
      this.setData({ error: message(e) });
    } finally {
      this.setData({ loading: false });
    }
  },
  async adopt() {
    const a = this.data.advice;
    if (!a || Date.parse(a.valid_until) < Date.now()) {
      toast(new Error("建议已过期，请刷新后采用"));
      return;
    }
    await this.advice();
    const latest = this.data.advice;
    if (!latest || latest.input_hash !== a.input_hash) {
      toast(new Error("建议依据已变化，请查看新建议后再次采用"));
      return;
    }
    const v = this.data.venues.findIndex(
      (v) => v.id === a.recommendation.venue_id,
    );
    if (v >= 0) this.setData({ venueIndex: v + 1 });
    this.save();
    if (v >= 0) void this.refreshHeat();
    if (this.data.mode === "free" && a.recommendation.target) {
      wx.setStorageSync("suggested_target:v2", a.recommendation.target);
      wx.navigateTo({ url: "/pages/plans/index?adopt=1" });
    }
  },
  cancelDailyFortune() {
    fortuneGeneration += 1;
    this.setData({
      dailyFortuneError: "",
      dailyFortuneLoading: false,
      dailyFortune: emptyDailyFortuneView(),
    });
  },
  dailyFortuneToggle() {
    const open = !this.data.dailyFortuneOpen;
    this.setData({ dailyFortuneOpen: open });
    if (!open) return;
    // Reopening always re-validates: an old payload is cleared, never shown as fresh.
    void this.loadDailyFortune();
  },
  dailyFortuneClose() {
    this.setData({ dailyFortuneOpen: false });
  },
  dailyFortuneRefresh() {
    void this.loadDailyFortune();
  },
  dailyFortuneRetry() {
    void this.loadDailyFortune();
  },
  // Deliberately not awaited by load(): a hanging network must never block home.
  async loadDailyFortune() {
    const generation = ++fortuneGeneration;
    this.setData({
      dailyFortune: emptyDailyFortuneView(),
      dailyFortuneError: "",
      dailyFortuneLoading: false,
    });
    if (!this.data.features.daily_fortune) return;
    if (!session()) return;
    const subjectId = session()?.subject_id || "";
    this.setData({ dailyFortuneLoading: true });
    try {
      const v = this.data.venues[this.data.venueIndex - 1];
      const r = await request<DailyFortuneData>(
        "GET",
        "/me/daily-fortune" + (v?.id ? "?venue_id=" + encodeURIComponent(v.id) : ""),
      );
      if (generation !== fortuneGeneration) return;
      // Account changed while awaiting: this answer belongs to another subject.
      if ((session()?.subject_id || "") !== subjectId) return;
      this.setData({
        dailyFortune: buildDailyFortuneView(r, Date.now()),
        dailyFortuneError: "",
      });
    } catch (e) {
      if (generation !== fortuneGeneration) return;
      this.setData({
        dailyFortune: emptyDailyFortuneView(),
        dailyFortuneError: message(e) || "今日跑签暂不可用，请稍后重试。",
      });
    } finally {
      if (generation === fortuneGeneration)
        this.setData({ dailyFortuneLoading: false });
    }
  },
  async fortune() {
    if (this.data.fortuneLoading) return;
    if (this.data.fortune) {
      this.showFortune();
      return;
    }
    this.setData({ fortuneLoading: true });
    try {
      const r = await request<{ result: Advice }>("POST", "/fortune/draw");
      this.setData({ fortune: r.result.recommendation.headline });
      this.showFortune();
    } catch (e) {
      toast(e);
    } finally {
      this.setData({ fortuneLoading: false });
    }
  },
  showFortune() {
    wx.showModal({
      title: "每日跑签",
      content: this.data.fortune + "\n\n每日一签，仅作趣味鼓励，不影响训练建议和校园成绩。",
      showCancel: false,
      confirmText: "收下鼓励",
    });
  },
  petOverlayChange(e: WechatMiniprogram.CustomEvent<{ open: boolean }>) {
    this.setData({ petSheetOpen: e.detail.open });
  },
  resume() {
    wx.navigateTo({ url: "/pages/run/index" });
  },
  profile() {
    wx.navigateTo({ url: "/pages/profile/index" });
  },
  personalChange(e: WechatMiniprogram.PickerChange) { this.setData({ personalIndex: Number(e.detail.value) }); },
  plans() {
    wx.navigateTo({ url: this.data.features.personal_plans ? "/pages/schedule/index" : "/pages/plans/index" });
  },
  start() {
    void this.startWith(false);
  },
  demo() {
    void this.startWith(true);
  },
  async startWith(demo: boolean) {
    try {
      if (!session()) throw new Error("请先登录");
      if (this.data.remoteActive) throw new Error("请先处理服务端的未完成记录");
      if (!this.data.features.plans && this.data.mode !== "free") throw new Error("当前仅开放自由跑");
      const v = this.data.venues[this.data.venueIndex - 1],
        p = this.data.plans[this.data.planIndex];
      if (this.data.mode !== "free" && !p) throw new Error("请先选择计划");
      if (v && v.opening_status !== "open")
        throw new Error("当前场地开放条件不明确或已关闭");
      if (demo && v && !v.is_demo)
        throw new Error("演示回放仅可选择 DEMO 场地");
      if (this.data.selfIndex === 2)
        throw new Error("你自评身体不适，请先休息并重新确认状态");
      if (current()) {
        this.resume();
        return;
      }
      const confirm = await new Promise<boolean>((resolve) =>
        wx.showModal({
          title: demo ? "开始合成轨迹演示" : "开始前台跑步",
          content: demo
            ? "使用 200 米 / 40 秒固定轨迹，明确标为回放。校园 DEMO 判定仅供开发验证。"
            : "保持小程序前台和屏幕常亮，手动锁屏或切出会中断采集。请确认场地实际允许进入；",
          success: (r) => resolve(r.confirm),
        }),
      );
      if (!confirm) return;
      const rules = p?.latest_version?.rules,
        target =
          this.data.mode === "campus" && rules
            ? {
                distance_m: rules.min_distance_m,
                min_pace_s_per_km: rules.min_pace_s_per_km,
                max_pace_s_per_km: rules.max_pace_s_per_km,
              }
            : p?.target || {};
      const personal = this.data.mode === "custom" ? p : this.data.mode === "campus" ? this.data.personalItems[this.data.personalIndex - 1] : undefined;
      await beginRun(
        {
          mode: this.data.mode as "free",
          venue_id: v?.id,
          user_plan_id: this.data.mode === "custom" && !personal?.personal_plan_item_id ? p?.id : undefined,
          personal_plan_item_id: personal?.personal_plan_item_id,
          personal_schedule_version: personal?.personal_plan_item_id ? personal.schedule_version : undefined,
          plan_version_id:
            this.data.mode === "campus" ? p?.latest_version?.id : undefined,
          cached_target: this.data.mode === "custom" && !personal?.personal_plan_item_id ? target : undefined,
          recording_source: demo ? "replay" : "foreground",
        },
        target,
        v?.lap_config,
      );
      this.resume();
    } catch (e) {
      this.setData({ error: message(e), active: !!current() });
    }
  },
});
