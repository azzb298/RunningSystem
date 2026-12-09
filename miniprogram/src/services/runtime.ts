import { Journal, wxStorage } from "./journal";
import { Collector } from "./collector";
import { ForegroundLocation, wxScreen } from "./device";
import { PocketScreen, PocketGuard } from "./pocket";
import { SyncService } from "./sync";
import { request, session, message } from "./api";
import { liveStats } from "./meter";
import { Meta, StartRequest, Target, LapConfig, uuid } from "./types";
import { Reminders, VoiceQueue, WxAudio } from "./reminders";
import { replayCases } from "../dev/fixtures.generated";
export const screen = new PocketScreen(wxScreen, wxStorage);
export class RunRuntime {
  collector: Collector;
  syncer: SyncService;
  guard = new PocketGuard();
  pocket = false;
  error = "";
  captureError = "";
  ready = false;
  lastReminder = "";
  private reminders: Reminders;
  private voice: VoiceQueue;
  private timer?: ReturnType<typeof setInterval>;
  private count = 0;
  private activation = 0;
  private activating?: Promise<void>;
  constructor(public journal: Journal) {
    this.collector = new Collector(
      journal,
      journal.meta.request.recording_source === "foreground"
        ? new ForegroundLocation()
        : undefined,
    );
    this.syncer = new SyncService(journal, { request });
    const prefs = wx.getStorageSync("preferences:v2") || {};
    this.reminders = new Reminders(
      journal.meta.target,
      prefs.pace_reminders !== false,
    );
    this.voice = new VoiceQueue(new WxAudio(prefs.voice_volume ?? 0.7));
    this.voice.enabled = prefs.voice_enabled !== false;
  }
  stats() {
    return liveStats(
      this.journal.points(),
      this.journal.events(),
      this.journal.meta.request.started_at,
      Date.parse(this.journal.ending()?.ended_at || "") || Date.now(),
      this.journal.meta.lapConfig,
    );
  }
  activate(): Promise<void> {
    if (!this.activating)
      this.activating = this.activateOnce().finally(() => {
        this.activating = undefined;
      });
    return this.activating;
  }
  private async activateOnce() {
    if (this.journal.ending()) return;
    const activation = ++this.activation;
    try {
      if (!this.journal.meta.remoteId && (this.journal.meta.request.mode === "campus" || this.journal.meta.request.personal_plan_item_id)) await this.sync();
      await screen.awake();
      if (activation !== this.activation) {
        await screen.exit(false);
        return;
      }
      await this.collector.show();
      if (activation !== this.activation) {
        await this.collector.hide();
        await screen.exit(false);
        return;
      }
      this.captureError = "";
      this.ready = true;
    } catch (e) {
      this.ready = false;
      this.captureError = message(e);
      await screen.exit(false).catch(() => {});
    }
    if (activation === this.activation && !this.timer)
      this.timer = setInterval(() => this.tick(), 1000);
  }
  private tick() {
    try {
      this.count++;
      if (this.count % 5 === 0) this.journal.flush();
      if (this.count % 15 === 0) void this.sync().catch(() => {});
      const reminders = this.reminders.tick(
        this.stats(),
        Date.now(),
        this.collector.paused ||
          this.collector.hidden ||
          !this.ready ||
          this.collector.stopped,
      );
      if (reminders.length)
        this.lastReminder = reminders.sort(
          (a, b) => b.priority - a.priority,
        )[0].text;
      this.voice.enqueue(reminders);
      this.guard.tick(Date.now());
    } catch (e) {
      this.error = message(e);
      void this.hide();
    }
  }
  async sync() {
    if (session()?.subject_id !== this.journal.meta.userId) throw new Error("请使用此记录所属账号登录后同步");
    try {
      await this.syncer.sync();
      this.error = this.collector.error;
    } catch (e) {
      this.error = message(e);
      throw e;
    }
  }
  async hide() {
    this.activation++;
    this.ready = false;
    if (this.timer) clearInterval(this.timer);
    this.timer = undefined;
    this.voice.stop();
    try {
      await this.collector.hide();
      this.journal.flush();
    } catch (e) {
      this.error = message(e);
    } finally {
      this.pocket = false;
      this.guard.lock();
      await screen.exit(false).catch((e) => {
        this.error = message(e);
      });
    }
  }
  async enterPocket() {
    await screen.enter();
    this.pocket = true;
    this.guard.lock();
  }
  async exitPocket() {
    await screen.exit(true);
    this.pocket = false;
    this.guard.lock();
  }
  get voiceEnabled() {
    return this.voice.enabled;
  }
  toggleVoice() {
    this.voice.enabled = !this.voice.enabled;
    if (!this.voice.enabled) this.voice.stop();
  }
  async abandon() {
    await this.hide();
    const j = this.journal;
    if (j.meta.synced) throw new Error("已保存记录不能从这里放弃");
    // Wait for any outstanding retry before atomically cancelling this UUID.
    await this.syncer.sync().catch(() => {});
    if (j.meta.synced) throw new Error("记录已完成同步，请查看结果");
    const remote = await request<import("./types").ServerRun>(
      "POST",
      "/runs:cancel-start",
      j.meta.request,
    );
    j.saveMeta({
      discarded: true,
      remoteId: remote.id,
      server: remote,
      notice: "用户放弃，不计入；本地原始分块保留",
    });
    clearFinished();
  }
  async end() {
    if (this.timer) clearInterval(this.timer);
    this.timer = undefined;
    this.voice.stop();
    try {
      await this.collector.end();
    } finally {
      this.pocket = false;
      await screen.exit(false);
    }
    await this.sync();
  }
}
let active: RunRuntime | undefined;
export function current(): RunRuntime | undefined {
  const user = session()?.subject_id;
  if (active && active.journal.meta.userId !== user) {
    void active.hide().catch(() => {});
    active = undefined;
  }
  if (active) return active;
  if (!user) return;
  const meta = Journal.records(wxStorage, user).find(
    (m) => !m.synced && !m.discarded,
  );
  if (meta) active = new RunRuntime(Journal.load(wxStorage, meta));
  return active;
}
export function clearFinished() {
  if (active?.journal.meta.synced || active?.journal.meta.discarded)
    active = undefined;
}
export function localRecords() {
  const user = session()?.subject_id;
  return user ? Journal.records(wxStorage, user) : [];
}
export function openLocal(meta: Meta) {
  active = new RunRuntime(Journal.load(wxStorage, meta));
  return active;
}
export async function beginRun(
  input: Omit<StartRequest, "client_uuid" | "started_at">,
  target: Target,
  lapConfig?: LapConfig,
) {
  if (current()) throw new Error("请先恢复或同步上一条本地记录");
  const user = session()?.subject_id;
  if (!user) throw new Error("请先登录");
  const id = uuid(),
    start = new Date(
      Date.now() - (input.recording_source === "replay" ? 40000 : 0),
    ).toISOString();
  const meta: Meta = {
    id,
    userId: user,
    request: { ...input, client_uuid: id, started_at: start },
    target,
    lapConfig,
    ackPoint: 0,
    ackEvent: 0,
    synced: false,
    updatedAt: start,
  };
  active = new RunRuntime(new Journal(wxStorage, meta, true));
  // Persist before remote start, so a lost response can always reuse the same key.
  try {
    await active.sync();
  } catch (e) {
    if (input.mode === "campus" || input.personal_plan_item_id) {
      active.error = message(e);
      throw e;
    }
    active.error = message(e);
  }
  if (input.recording_source === "replay") {
    for (const p of replayCases.square.points)
      active.collector.point(
        { latitude: p.latitude, longitude: p.longitude, accuracy: p.accuracy },
        Date.parse(start) + p.offset_s * 1000,
      );
    active.journal.flush();
  }
  return active;
}
export function networkRestored() {
  try {
    void current()
      ?.sync()
      .catch(() => {});
  } catch (error) {
    wx.showToast({
      title: message(error).slice(0, 70),
      icon: "none",
      duration: 3000,
    });
  }
}
