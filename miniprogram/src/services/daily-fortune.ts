// S10 core daily fortune. Read-only projection of server-side data: this module
// never computes, invents or persists fortune content, only presents what the
// backend returned and labels missing/expired feeds honestly.
export type DailyFeed = {
  status: "available" | "expired" | "unavailable" | string;
  source: string | null;
  observed_at: string | null;
  expires_at: string | null;
  text: string | null;
};

export type DailyGoal = {
  name: string;
  target?: {
    distance_m?: number;
    duration_s?: number;
    min_pace_s_per_km?: number;
    max_pace_s_per_km?: number;
  };
};

export type DailyFortuneData = {
  business_date: string;
  as_of: string;
  weather: DailyFeed;
  air_quality: DailyFeed;
  venue: {
    status: "available" | "unselected" | "unavailable" | string;
    as_of: string | null;
    name: string | null;
    opening_status: "open" | "closed" | "unknown" | string;
    is_demo: boolean;
  };
  goals: {
    status: "available" | "unavailable" | string;
    as_of: string | null;
    items: DailyGoal[];
  };
  advice: { status: "available" | string; as_of: string | null; text: string | null };
};

export type DailyFortuneView = {
  date: string;
  weatherLine: string;
  weatherSource: string;
  weatherTime: string;
  weatherState: "ok" | "stale" | "missing";
  airLine: string;
  airSource: string;
  airTime: string;
  airState: "ok" | "stale" | "missing";
  venueLine: string;
  venueSource: string;
  venueTime: string;
  venueState: "ok" | "stale" | "missing";
  goalLines: string[];
  goalSource: string;
  goalTime: string;
  goalState: "ok" | "stale" | "missing";
  adviceLine: string;
  adviceSource: string;
  adviceTime: string;
  adviceState: "ok" | "stale" | "missing";
};

// Backend dates are Asia/Shanghai. Formatting is done against a fixed +8 offset
// so the mini program never depends on the device timezone or locale APIs.
export function formatShanghai(value: string | null | undefined): string {
  if (!value) return "";
  const ms = Date.parse(value);
  if (Number.isNaN(ms)) return "";
  const shifted = new Date(ms + 8 * 3600 * 1000);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(shifted.getUTCMonth() + 1)}-${pad(shifted.getUTCDate())} ${pad(shifted.getUTCHours())}:${pad(shifted.getUTCMinutes())}`;
}

function formatDistance(m: number): string {
  return m >= 1000 ? `${m / 1000} 公里` : `${m} 米`;
}

function formatDuration(s: number): string {
  return s >= 60 && s % 60 === 0 ? `${s / 60} 分钟` : `${s} 秒`;
}

function formatGoal(item: DailyGoal): string {
  const parts: string[] = [];
  const t = item.target || {};
  if (typeof t.distance_m === "number") parts.push(`距离 ${formatDistance(t.distance_m)}`);
  if (typeof t.duration_s === "number") parts.push(`时长 ${formatDuration(t.duration_s)}`);
  if (typeof t.min_pace_s_per_km === "number" || typeof t.max_pace_s_per_km === "number") {
    const lo = typeof t.min_pace_s_per_km === "number" ? t.min_pace_s_per_km : null;
    const hi = typeof t.max_pace_s_per_km === "number" ? t.max_pace_s_per_km : null;
    if (lo !== null && hi !== null) parts.push(`配速 ${lo}～${hi} 秒/公里`);
    else if (lo !== null) parts.push(`配速不快于 ${lo} 秒/公里`);
    else if (hi !== null) parts.push(`配速不慢于 ${hi} 秒/公里`);
  }
  return parts.length ? `${item.name}：${parts.join(" · ")}` : item.name;
}

// Expired or unavailable feeds never show their old text as if it were fresh.
function feedText(
  feed: DailyFeed | undefined,
  label: string,
  at: number,
): { line: string; state: "ok" | "stale" | "missing" } {
  const text = (feed?.text || "").trim();
  // Each feed expires on its own clock; "available" is not proof of freshness.
  const expiresAt = feed?.expires_at ? Date.parse(feed.expires_at) : NaN;
  const expired = !Number.isNaN(expiresAt) && !Number.isNaN(at) && at >= expiresAt;
  if (feed?.status === "expired" || expired)
    return { line: `${label}信息已过期，暂无最新数据。`, state: "stale" };
  if (feed?.status === "available" && text) return { line: text, state: "ok" };
  return { line: `${label}暂不可用。`, state: "missing" };
}

export function buildDailyFortuneView(data: DailyFortuneData, at: number): DailyFortuneView {
  const weather = feedText(data.weather, "天气", at);
  const air = feedText(data.air_quality, "空气质量", at);
  const venue = data.venue;
  let venueLine = "未选择场地，跑签可能不完整。";
  let venueState: "ok" | "stale" | "missing" = "missing";
  if (venue.status === "available" && venue.name) {
    const status =
      venue.opening_status === "open" ? "开放" : venue.opening_status === "closed" ? "已关闭" : "开放情况待确认";
    venueLine = `${venue.name}（${status}）` + (venue.is_demo ? " · DEMO 演示场地，非真实开放信息" : "");
    venueState = "ok";
  } else if (venue.status === "unselected") {
    venueLine = "未选择场地，跑签可能不完整。";
  } else if (venue.status === "unavailable") {
    venueLine = "场地信息暂不可用。";
  }
  const goalLines = (data.goals?.items || []).map(formatGoal);
  const goalState: "ok" | "stale" | "missing" =
    data.goals?.status === "available" && goalLines.length ? "ok" : "missing";
  const adviceText = (data.advice?.text || "").trim();
  const adviceState: "ok" | "stale" | "missing" =
    data.advice?.status === "available" && adviceText ? "ok" : "missing";
  // Freshness is decided per feed by that feed's own expires_at (see feedText);
  // there is no arbitrary whole-payload age cutoff.
  const mark = (state: "ok" | "stale" | "missing"): "ok" | "stale" | "missing" =>
    state;
  return {
    date: data.business_date || "",
    weatherLine: weather.line,
    weatherSource: data.weather?.source || "",
    weatherTime: formatShanghai(data.weather?.observed_at),
    weatherState: mark(weather.state),
    airLine: air.line,
    airSource: data.air_quality?.source || "",
    airTime: formatShanghai(data.air_quality?.observed_at),
    airState: mark(air.state),
    venueLine,
    venueSource: venue.as_of ? "场地状态" : "",
    venueTime: formatShanghai(venue.as_of),
    venueState: mark(venueState),
    goalLines,
    goalSource: data.goals?.status === "available" ? "今日目标" : "",
    goalTime: formatShanghai(data.goals?.as_of),
    goalState: mark(goalState),
    adviceLine: adviceText || "今日暂无跑签建议。",
    adviceSource: adviceText ? "跑签建议" : "",
    adviceTime: formatShanghai(data.advice?.as_of),
    adviceState: mark(adviceState),
  };
}

export function emptyDailyFortuneView(): DailyFortuneView {
  return {
    date: "",
    weatherLine: "",
    weatherSource: "",
    weatherTime: "",
    weatherState: "missing",
    airLine: "",
    airSource: "",
    airTime: "",
    airState: "missing",
    venueLine: "",
    venueSource: "",
    venueTime: "",
    venueState: "missing",
    goalLines: [],
    goalSource: "",
    goalTime: "",
    goalState: "missing",
    adviceLine: "",
    adviceSource: "",
    adviceTime: "",
    adviceState: "missing",
  };
}
