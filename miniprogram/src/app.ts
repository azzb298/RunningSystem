import { current, screen, networkRestored } from "./services/runtime";
import { toast } from "./services/api";
App({
  onLaunch() {
    void screen.recover().catch(toast);
    wx.onNetworkStatusChange((s) => {
      if (s.isConnected) networkRestored();
    });
  },
  onHide() {
    try {
      void current()?.hide();
    } catch (error) {
      toast(error);
    }
  },
  onShow() {
    try {
      if (current())
        current()!.journal.saveMeta({
          notice: "已返回前台，请进入运动页恢复；切出时段不补造轨迹。",
        });
    } catch (error) {
      toast(error);
    }
  },
});
