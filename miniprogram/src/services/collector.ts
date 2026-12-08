import { Journal } from "./journal";
import { Coordinate, Point, RunEvent, uuid } from "./types";
export interface LocationPort {
  start(
    onPoint: (
      p: Coordinate & { accuracy: number; speed_mps?: number | null },
    ) => void,
    onError: () => void,
  ): Promise<void>;
  stop(): Promise<void>;
}
export class Collector {
  private lastPointAt = -Infinity;
  private running = false;
  private starting?: Promise<void>;
  stopped = false;
  error = "";
  constructor(
    public journal: Journal,
    private location?: LocationPort,
    private now = () => Date.now(),
  ) {}
  get paused() {
    const events = this.journal
      .events()
      .filter((e) => e.kind === "pause" || e.kind === "resume");
    return events[events.length - 1]?.kind === "pause";
  }
  get hidden() {
    const events = this.journal
      .events()
      .filter((e) => e.kind === "hide" || e.kind === "show");
    return events[events.length - 1]?.kind === "hide";
  }
  point(
    p: Coordinate & { accuracy: number; speed_mps?: number | null },
    when = this.now(),
  ) {
    if (this.stopped || this.paused || this.hidden || this.journal.ending())
      return;
    const previous = this.journal.points().slice(-1)[0];
    if (previous && when < Date.parse(previous.collected_at)) {
      this.error = "设备时钟回退，采集已停止；请检查时间后恢复。";
      void this.location?.stop();
      this.running = false;
      this.stopped = true;
      return;
    }
    if (when - this.lastPointAt < 1000) return;
    this.lastPointAt = when;
    try {
      const points = this.journal.points();
      const value: Point = {
        ...p,
        seq: points.length + 1,
        collected_at: new Date(when).toISOString(),
      };
      this.journal.append({ type: "point", value });
    } catch {
      this.error =
        "本地保存失败，已停止采集；旧记录保留，请恢复存储后结束并同步。";
      void this.location?.stop();
      this.running = false;
      this.stopped = true;
      throw new Error(this.error);
    }
  }
  event(kind: RunEvent["kind"], when = this.now()) {
    this.journal.append({
      type: "event",
      value: {
        seq: this.journal.events().length + 1,
        event_id: uuid(),
        kind,
        occurred_at: new Date(when).toISOString(),
      },
    });
  }
  async attach() {
    if (this.starting) return this.starting;
    if (this.running || !this.location || this.journal.ending()) return;
    this.starting = this.location
      .start(
        (p) => {
          try {
            this.point(p);
          } catch {}
        },
        () => {
          this.error = "定位暂不稳定，缺失段不会补齐。";
        },
      )
      .then(() => {
        this.running = true;
        this.stopped = false;
        this.error = "";
      })
      .finally(() => {
        this.starting = undefined;
      });
    return this.starting;
  }
  pause() {
    if (this.paused || this.journal.ending()) throw new Error("当前不能暂停");
    this.event("pause");
  }
  resume() {
    if (!this.paused || this.journal.ending()) throw new Error("当前不能继续");
    this.event("resume");
  }
  async hide() {
    if (this.journal.ending() || this.hidden) return;
    this.running = false;
    try {
      this.event("hide");
    } finally {
      await this.location?.stop();
    }
  }
  async show() {
    if (this.journal.ending()) return;
    if (this.hidden) this.event("show");
    else if (this.journal.meta.restored) {
      this.event("location_gap");
      this.journal.saveMeta({
        restored: false,
        notice: "上次运行中断，未采集时段不会补造。",
      });
    }
    await this.attach();
  }
  async end() {
    if (this.journal.ending()) return;
    await this.location?.stop();
    this.running = false;
    this.journal.flush();
    this.journal.append({
      type: "end",
      value: {
        ended_at: new Date(this.now()).toISOString(),
        last_point_seq: this.journal.points().length,
        last_event_seq: this.journal.events().length,
      },
    });
  }
}
