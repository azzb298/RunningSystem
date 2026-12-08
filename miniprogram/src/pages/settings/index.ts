import { wxStorage } from "../../services/journal";
import { request, message, toast, logout } from "../../services/api";
import { current, localRecords } from "../../services/runtime";
Page({
  data: {
    voice_enabled: true,
    pace_reminders: true,
    voice_volume: 0.7,
    error: "",
  },
  onLoad() {
    void request<typeof this.data>("GET", "/me/settings")
      .then((p) => {
        wx.setStorageSync("preferences:v2", p);
        this.setData(p);
      })
      .catch((e) => this.setData({ error: message(e) }));
  },
  change(e: WechatMiniprogram.SwitchChange) {
    this.setData({ [e.currentTarget.dataset.key]: e.detail.value });
  },
  volume(e: WechatMiniprogram.SliderChange) {
    this.setData({ voice_volume: e.detail.value / 100 });
  },
  async save() {
    try {
      const p = {
        voice_enabled: this.data.voice_enabled,
        pace_reminders: this.data.pace_reminders,
        voice_volume: this.data.voice_volume,
      };
      await request("POST", "/me/settings", p);
      wx.setStorageSync("preferences:v2", p);
      toast(new Error("设置已保存，下次开始运动时应用"));
    } catch (e) {
      this.setData({ error: message(e) });
    }
  },
  cleanup() {
    wx.showModal({
      title: "清理已同步的本机缓存？",
      content:
        "仅清理服务端确认已完成的本地分块；待上传和已放弃记录保留。清理后可联网从历史查看。",
      success: (r) => {
        if (r.confirm) void this.clean();
      },
    });
  },
  async clean() {
    try {
      let count = 0;
      for (const meta of localRecords().filter((m) => m.synced)) {
        const remote = await request<{ state: string }>(
          "GET",
          "/runs/" + meta.remoteId,
        );
        if (remote.state !== "completed") continue;
        const prefix = `run:v2:${meta.userId}:${meta.id}:`;
        for (const key of wxStorage.keys().filter((k) => k.startsWith(prefix)))
          wxStorage.remove(key);
        count++;
      }
      toast(new Error(`已清理 ${count} 条已同步缓存`));
    } catch (e) {
      toast(e);
    }
  },
  async logout() {
    try {
      if (
        current() &&
        !current()!.journal.meta.synced &&
        !current()!.journal.meta.discarded
      )
        throw new Error("请先结束并同步本地运动记录");
      await logout();
      wx.switchTab({ url: "/pages/mine/index" });
    } catch (e) {
      toast(e);
    }
  },
  debug(e: WechatMiniprogram.TouchEvent) {
    wx.navigateTo({ url: "/pages/" + e.currentTarget.dataset.page + "/index" });
  },
});
