import { features, BASE_FEATURES } from "../../services/features";
import { recordStatus, reasonText } from "../../services/records";
import {
  request,
  km,
  duration,
  pace,
  message,
  toast,
} from "../../services/api";
import { ServerRun, Point } from "../../services/types";
type Analysis = {
  state: string;
  input_hash: string;
  result: {
    source: string;
    status: string;
    recommendation: { headline: string; body: string };
    reasons: string[];
  } | null;
};
Page({
  data: {
    features: { ...BASE_FEATURES },
    personalLabel: "",
    personalReasons: "",
    validityLabel: "",
    validityReasons: "",
    id: "",
    loading: false,
    error: "",
    run: null as ServerRun | null,
    distance: "—",
    recorded: "—",
    moving: "—",
    elapsed: "—",
    pace: "—",
    analysis: null as Analysis | null,
    points: [] as Point[],
    polyline: [] as Array<{
      points: Array<{ latitude: number; longitude: number }>;
      color: string;
      width: number;
      dottedLine: boolean;
    }>,
    latitude: 30,
    longitude: 120,
    routeNotice: "",
    splits: [] as Array<{ kilometre: number; pace: string; quality: string }>,
    feeling: "",
    reasons: "",
    quality: "",
  },
  onLoad(options) {
    this.setData({ id: options.id || "" });
    void this.load();
  },
  async load() {
    this.setData({ loading: true, error: "" });
    try {
      this.setData({ features: await features() });
      const r = await request<ServerRun>("GET", "/runs/" + this.data.id),
        s = r.statistics;
      this.setData({
        run: r,
        personalLabel: typeof r.extensions?.personal_plan === "object" ? ({ completed: "已完成", not_completed: "未达标", excluded: "不参与结算", not_associated: "未关联" }[r.extensions.personal_plan.status] || "未完成") : "未关联",
        personalReasons: typeof r.extensions?.personal_plan === "object" ? reasonText(r.extensions.personal_plan.reasons || []) : "",
        validityLabel: recordStatus(r),
        validityReasons: reasonText(r.validity?.reasons || []),
        distance: s ? km(s.effective_distance_m) : "—",
        recorded: s ? km(s.recorded_distance_m) : "—",
        moving: s ? duration(s.moving_s) : "—",
        elapsed: s ? duration(s.elapsed_s) : "—",
        pace: pace(s?.average_pace_s_per_km),
        splits: s
          ? s.splits.map((p) => ({ ...p, pace: pace(p.pace_s_per_km) }))
          : [],
        reasons: r.decision?.reasons.join("、") || "无校园判定",
        quality: reasonText(s?.quality_flags || []) || "未标记质量异常",
      });
      if (r.state === "completed") {
        if (this.data.features.assistant && r.validity?.status === "valid") void this.analysisStatus();
        void this.route();
      }
    } catch (e) {
      this.setData({ error: message(e) });
    } finally {
      this.setData({ loading: false });
    }
  },
  async route() {
    try {
      let offset: number | null = 0,
        points: Array<Point & { quality?: string[] }> = [];
      while (offset !== null) {
        const page: {
          items: Array<Point & { quality?: string[] }>;
          next_offset: number | null;
        } = await request<{
          items: Array<Point & { quality?: string[] }>;
          next_offset: number | null;
        }>("GET", `/runs/${this.data.id}/points?limit=100&offset=${offset}`);
        points.push(...page.items);
        offset = page.next_offset;
        if (points.length >= 10000) {
          this.setData({
            routeNotice: "路线预览最多 10000 点；完整记录保留在服务端。",
          });
          break;
        }
      }
      const lines: Array<{
        points: Array<{ latitude: number; longitude: number }>;
        color: string;
        width: number;
        dottedLine: boolean;
      }> = [];
      const edges = this.data.run?.statistics?.processed_segments;
      if (edges) {
        const bySeq = new Map(points.map(p => [p.seq, p]));
        for (const [a, b] of edges) {
          const start = bySeq.get(a), end = bySeq.get(b);
          if (start && end) lines.push({ points: [start, end], color: "#238332", width: 4, dottedLine: b !== a + 1 });
        }
      } else {
        // Legacy records: conservative preview, never connect a rejected point.
        for (let i = 1; i < points.length; i++) {
          const a = points[i - 1], b = points[i];
          if (!a.quality?.length && !b.quality?.length && b.seq === a.seq + 1 && Date.parse(b.collected_at) - Date.parse(a.collected_at) <= 15000) {
            lines.push({ points: [a, b], color: "#238332", width: 4, dottedLine: false });
          }
        }
      }
      this.setData({
        points,
        polyline: lines,
        latitude: points[0]?.latitude || 30,
        longitude: points[0]?.longitude || 120,
      });
    } catch (e) {
      this.setData({ routeNotice: message(e) });
    }
  },
  async analysisStatus() {
    try {
      this.setData({
        analysis: await request<Analysis>(
          "GET",
          `/runs/${this.data.id}/analysis`,
        ),
      });
    } catch (e) {
      toast(e);
    }
  },
  async analyze() {
    try {
      this.setData({
        analysis: await request<Analysis>(
          "POST",
          `/runs/${this.data.id}/analysis`,
        ),
      });
      toast(new Error("分析任务已保存，稍后可刷新查看"));
    } catch (e) {
      toast(e);
    }
  },
  async feeling(e: WechatMiniprogram.TouchEvent) {
    try {
      const value = e.currentTarget.dataset.value;
      await request("POST", `/runs/${this.data.id}/feedback`, {
        feeling: value,
      });
      this.setData({ feeling: value, analysis: null });
      await this.analyze();
    } catch (e) {
      toast(e);
    }
  },
});
