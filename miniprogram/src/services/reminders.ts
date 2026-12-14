import { Target } from "./types";
export type Reminder = {
  id: string;
  priority: number;
  expires: number;
  clips: string[];
  text: string;
};
type Stats = {
  distance_m: number;
  moving_s: number;
  pace_s_per_km: number | null;
  qualityOk: boolean;
  splits: Array<{ kilometre: number; pace_s_per_km: number }>;
};
export function numberClips(n: number): string[] {
  n = Math.max(0, Math.min(999, Math.floor(n)));
  if (n < 11) return ["n" + n];
  if (n < 100)
    return [
      ...(n >= 20 ? ["n" + Math.floor(n / 10)] : []),
      "n10",
      ...(n % 10 ? ["n" + (n % 10)] : []),
    ];
  return [
    "n" + Math.floor(n / 100),
    "hundred",
    ...(n % 100
      ? (n % 100 < 10 ? ["n0"] : []).concat(numberClips(n % 100))
      : []),
  ];
}
export class Reminders {
  private km = 0;
  private goal = false;
  private near = false;
  private badAt = -Infinity;
  private lastPace = -Infinity;
  private drift?: { kind: string; at: number };
  constructor(
    private target: Target,
    private paceEnabled = true,
  ) {}
  private goalReached(s: Stats, factor: number): boolean {
    const dist = this.target.distance_m,
      dur = this.target.duration_s;
    const needDist = typeof dist === "number" && dist > 0,
      needDur = typeof dur === "number" && dur > 0;
    if (!needDist && !needDur) return false;
    if (!Number.isFinite(s.distance_m) || !Number.isFinite(s.moving_s))
      return false;
    if (s.distance_m < 0 || s.moving_s < 0) return false;
    if (needDist && s.distance_m < dist * factor) return false;
    if (needDur && s.moving_s < dur * factor) return false;
    return this.paceInRange(s);
  }
  private paceInRange(s: Stats): boolean {
    const min = this.target.min_pace_s_per_km,
      max = this.target.max_pace_s_per_km;
    const hasMin = typeof min === "number" && Number.isFinite(min),
      hasMax = typeof max === "number" && Number.isFinite(max);
    if (!hasMin && !hasMax) return true;
    if (!(s.distance_m > 0) || !Number.isFinite(s.moving_s)) return false;
    const avg = (s.moving_s * 1000) / s.distance_m;
    if (!Number.isFinite(avg)) return false;
    if (hasMin && avg < min) return false;
    if (hasMax && avg > max) return false;
    return true;
  }
  tick(s: Stats, now: number, paused = false): Reminder[] {
    const out: Reminder[] = [],
      push = (id: string, priority: number, clips: string[], text: string) =>
        out.push({ id, priority, clips, text, expires: now + 15000 });
    if (paused) {
      this.drift = undefined;
      return out;
    }
    if (!s.qualityOk) {
      this.drift = undefined;
      if (now - this.badAt >= 60000) {
        push(
          "gps:" + Math.floor(now / 60000),
          4,
          ["gps"],
          "定位不稳定，请留意前台定位",
        );
        this.badAt = now;
      }
      return out;
    }
    for (const split of s.splits) {
      if (split.kilometre > this.km) {
        this.km = split.kilometre;
        const p = split.pace_s_per_km;
        push(
          "km:" + this.km,
          2,
          [
            "completed",
            ...numberClips(this.km),
            "kilometre",
            "pace",
            ...numberClips(p / 60),
            "minute",
            ...numberClips(p % 60),
            "second",
          ],
          `已完成 ${this.km} 公里，分段配速 ${Math.floor(p / 60)}分${Math.floor(p % 60)}秒`,
        );
      }
    }
    const reached = this.goalReached(s, 1);
    const near = this.goalReached(s, 0.9);
    if (reached && !this.goal) {
      this.goal = true;
      this.near = true;
      push("goal", 3, ["goal"], "已达到本地目标，校园结果以服务端为准");
    } else if (near && !this.near) {
      this.near = true;
      push("near", 3, ["near"], "即将达到本地目标");
    }
    const p = s.pace_s_per_km,
      kind =
        this.paceEnabled && p
          ? this.target.min_pace_s_per_km && p < this.target.min_pace_s_per_km
            ? "fast"
            : this.target.max_pace_s_per_km && p > this.target.max_pace_s_per_km
              ? "slow"
              : ""
          : "";
    if (!kind) this.drift = undefined;
    else if (this.drift?.kind !== kind) this.drift = { kind, at: now };
    else if (now - this.drift.at >= 20000 && now - this.lastPace >= 60000) {
      push(
        "pace:" + now,
        1,
        [kind],
        kind === "fast"
          ? "配速持续偏快，按体感放松"
          : "配速持续偏慢，可自行调整或休息",
      );
      this.lastPace = now;
      this.drift = undefined;
    }
    return out;
  }
}
export interface AudioPort {
  play(clip: string): Promise<void>;
  stop(): void;
}
export class VoiceQueue {
  private items: Reminder[] = [];
  private seen = new Set<string>();
  private playing = false;
  private generation = 0;
  enabled = true;
  constructor(
    private audio: AudioPort,
    private now = () => Date.now(),
  ) {}
  enqueue(items: Reminder[]) {
    if (!this.enabled) return;
    for (const item of items) {
      if (this.seen.has(item.id)) continue;
      this.seen.add(item.id);
      if (this.seen.size > 256)
        this.seen.delete(this.seen.values().next().value!);
      this.items.push(item);
    }
    this.items = this.items
      .filter((i) => i.expires > this.now())
      .sort((a, b) => b.priority - a.priority)
      .slice(0, 4);
    void this.drain();
  }
  stop() {
    this.generation++;
    this.items = [];
    this.audio.stop();
  }
  private async drain() {
    if (this.playing) return;
    this.playing = true;
    const generation = this.generation;
    try {
      while (
        this.items.length &&
        this.enabled &&
        generation === this.generation
      ) {
        const item = this.items.shift()!;
        if (item.expires <= this.now()) continue;
        for (const clip of item.clips) {
          if (
            !this.enabled ||
            generation !== this.generation ||
            item.expires <= this.now()
          )
            break;
          await this.audio.play(clip);
        }
      }
    } catch {
      this.items = [];
    } finally {
      this.playing = false;
      if (this.items.length) void this.drain();
    }
  }
}
export class WxAudio implements AudioPort {
  private audio?: WechatMiniprogram.InnerAudioContext;
  private done?: () => void;
  constructor(private volume = 0.7) {}
  play(clip: string): Promise<void> {
    return new Promise((resolve, reject) => {
      const a = wx.createInnerAudioContext();
      this.audio = a;
      a.volume = this.volume;
      a.obeyMuteSwitch = true;
      a.src = "/assets/voice/" + clip + ".wav";
      const timer = setTimeout(() => {
        a.destroy();
        this.audio = undefined;
        reject(new Error("语音超时"));
      }, 8000);
      this.done = () => {
        clearTimeout(timer);
        a.destroy();
        this.audio = undefined;
        resolve();
      };
      a.onEnded(this.done);
      a.onError(() => {
        clearTimeout(timer);
        a.destroy();
        this.audio = undefined;
        reject(new Error("语音未播放"));
      });
      a.play();
    });
  }
  stop() {
    if (this.audio) {
      this.audio.stop();
      this.done?.();
    }
  }
}
