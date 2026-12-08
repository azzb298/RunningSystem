import { Entry, Meta, Point, RunEvent, Finish } from "./types";
export interface StoragePort {
  get(key: string): unknown;
  set(key: string, value: unknown): void;
  remove(key: string): void;
  keys(): string[];
  capacity(): { usedKB: number; limitKB: number };
}
type Chunk = { index: number; entries: Entry[]; checksum: number };
function checksum(text: string): number {
  let h = 2166136261;
  for (let i = 0; i < text.length; i++)
    h = Math.imul(h ^ text.charCodeAt(i), 16777619);
  return h >>> 0;
}
export class Journal {
  meta: Meta;
  private chunks: Entry[] = [];
  private pending: Entry[] = [];
  private nextChunk = 0;
  private prefix: string;
  constructor(
    private storage: StoragePort,
    meta: Meta,
    create = false,
  ) {
    this.prefix = `run:v2:${meta.userId}:${meta.id}:`;
    this.meta = meta;
    if (create) {
      if (storage.get(this.prefix + "head"))
        throw new Error("记录已存在，禁止覆盖");
      this.saveMeta({});
    } else {
      let index = 0;
      for (;;) {
        const chunk = storage.get(this.key(index)) as Chunk | undefined;
        if (!chunk) break;
        if (
          chunk.index !== index ||
          checksum(JSON.stringify(chunk.entries)) !== chunk.checksum
        )
          throw new Error("本地记录校验失败，原数据已保留，请勿覆盖");
        this.chunks.push(...chunk.entries);
        index++;
      }
      const keys = storage
        .keys()
        .filter((k) => k.startsWith(this.prefix + "chunk:"));
      if (keys.length !== index)
        throw new Error("本地分块缺失，原记录保留，不能假装完整");
      this.nextChunk = index;
    }
  }
  private key(index: number) {
    return this.prefix + "chunk:" + String(index).padStart(6, "0");
  }
  saveMeta(change: Partial<Meta>) {
    const next = {
      ...this.meta,
      ...change,
      updatedAt: new Date().toISOString(),
    };
    this.storage.set(this.prefix + "head", next);
    this.meta = next;
  }
  entries(): Entry[] {
    return [...this.chunks, ...this.pending];
  }
  points(): Point[] {
    return this.entries()
      .filter((e): e is Extract<Entry, { type: "point" }> => e.type === "point")
      .map((e) => e.value);
  }
  events(): RunEvent[] {
    return this.entries()
      .filter((e): e is Extract<Entry, { type: "event" }> => e.type === "event")
      .map((e) => e.value);
  }
  ending(): Finish | undefined {
    return this.entries()
      .filter((e): e is Extract<Entry, { type: "end" }> => e.type === "end")
      .slice(-1)[0]?.value;
  }
  append(entry: Entry) {
    if (this.ending()) throw new Error("本地已结束，禁止追加");
    this.pending.push(entry);
    if (this.pending.length >= 20 || entry.type !== "point") this.flush();
  }
  flush() {
    if (!this.pending.length) return;
    const entries = this.pending.slice(),
      json = JSON.stringify(entries),
      info = this.storage.capacity();
    if (info.limitKB - info.usedKB < (json.length * 2) / 1024 + 256)
      throw new Error("本地存储空间不足，采集已停止；旧记录保留，请先完成同步");
    const chunk: Chunk = {
      index: this.nextChunk,
      entries,
      checksum: checksum(json),
    };
    const old = this.storage.get(this.key(this.nextChunk)) as Chunk | undefined;
    if (old && old.checksum !== chunk.checksum)
      throw new Error("拒绝覆盖已保存分块");
    this.storage.set(this.key(this.nextChunk), chunk);
    this.chunks.push(...entries);
    this.pending = [];
    this.nextChunk++;
    this.saveMeta({}); // A crash here is recovered by scanning durable chunks.
  }
  static records(storage: StoragePort, userId: string): Meta[] {
    return storage
      .keys()
      .filter((k) => k.startsWith(`run:v2:${userId}:`) && k.endsWith(":head"))
      .map((k) => storage.get(k) as Meta)
      .filter(Boolean)
      .sort((a, b) => b.updatedAt.localeCompare(a.updatedAt));
  }
  static load(storage: StoragePort, meta: Meta): Journal {
    return new Journal(storage, { ...meta, restored: true });
  }
}
export const wxStorage: StoragePort = {
  get(k) {
    return wx.getStorageSync(k) || undefined;
  },
  set(k, v) {
    wx.setStorageSync(k, v);
  },
  remove(k) {
    wx.removeStorageSync(k);
  },
  keys() {
    return wx.getStorageInfoSync().keys;
  },
  capacity() {
    const i = wx.getStorageInfoSync();
    return { usedKB: i.currentSize, limitKB: i.limitSize };
  },
};
