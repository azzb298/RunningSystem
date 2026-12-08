import { StoragePort } from "./journal";
export interface ScreenPort {
  getBrightness(): Promise<number>;
  setBrightness(value: number): Promise<void>;
  keepScreenOn(value: boolean): Promise<void>;
}
export class PocketScreen {
  private key = "screen_restore:v2";
  constructor(
    private screen: ScreenPort,
    private storage: StoragePort,
  ) {}
  async recover() {
    if (typeof this.storage.get(this.key) === "number") await this.exit(false);
  }
  async awake() {
    if (typeof this.storage.get(this.key) !== "number")
      this.storage.set(this.key, await this.screen.getBrightness());
    await this.screen.keepScreenOn(true);
  }
  async enter() {
    const value = await this.screen.getBrightness();
    if (typeof this.storage.get(this.key) !== "number")
      this.storage.set(this.key, value);
    try {
      await this.screen.keepScreenOn(true);
      await this.screen.setBrightness(0.12);
    } catch (error) {
      await this.exit(false);
      throw error;
    }
  }
  async exit(keepAwake = true) {
    let failed = false;
    const value = this.storage.get(this.key);
    if (typeof value === "number") {
      try {
        await this.screen.setBrightness(value);
      } catch {
        failed = true;
      }
    }
    try {
      await this.screen.keepScreenOn(keepAwake);
    } catch {
      failed = true;
    }
    if (failed)
      throw new Error("屏幕设置恢复失败，请手动检查并重试；恢复信息已保留。");
    if (!keepAwake) this.storage.remove(this.key);
  }
}
export class PocketGuard {
  locked = true;
  private began?: number;
  private armedUntil = 0;
  private unlockedUntil = 0;
  touchStart(now: number) {
    this.began = now;
  }
  touchEnd(now: number) {
    if (this.began !== undefined && now - this.began >= 700)
      this.armedUntil = now + 5000;
    this.began = undefined;
    return this.armedUntil > now;
  }
  slide(value: number, now: number) {
    if (value >= 95 && now <= this.armedUntil && this.armedUntil > 0) {
      this.locked = false;
      this.unlockedUntil = now + 20000;
      this.armedUntil = 0;
      return true;
    }
    return false;
  }
  tick(now: number) {
    if (now >= this.unlockedUntil) this.locked = true;
    return this.locked;
  }
  lock() {
    this.locked = true;
    this.armedUntil = this.unlockedUntil = 0;
  }
}
