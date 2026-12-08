import { LocationPort } from "./collector";
import { ScreenPort } from "./pocket";
function call<T>(
  fn: (o: { success: (value: T) => void; fail: () => void }) => void,
): Promise<T> {
  return new Promise((resolve, reject) =>
    fn({
      success: resolve,
      fail: () =>
        reject(new Error("设备接口未成功，请检查隐私声明、权限与平台支持。")),
    }),
  );
}
export class ForegroundLocation implements LocationPort {
  private generation = 0;
  private handler?: WechatMiniprogram.OnLocationChangeCallback;
  private failure?: WechatMiniprogram.OnLocationChangeErrorCallback;
  async start(
    onPoint: Parameters<LocationPort["start"]>[0],
    onError: () => void,
  ) {
    const generation = ++this.generation;
    const check = () => {
      if (generation !== this.generation)
        throw new Error("已切出前台，本次定位启动已取消，请返回后重试。");
    };
    await call((o) => wx.requirePrivacyAuthorize(o));
    check();
    await call((o) => wx.authorize({ ...o, scope: "scope.userLocation" }));
    check();
    this.handler = (p) => {
      if (generation !== this.generation) return;
      onPoint({
        latitude: p.latitude,
        longitude: p.longitude,
        accuracy: p.accuracy,
        speed_mps: p.speed >= 0 ? p.speed : null,
      });
    };
    this.failure = () => onError();
    wx.onLocationChange(this.handler);
    wx.onLocationChangeError(this.failure);
    try {
      await call((o) => wx.startLocationUpdate({ ...o, type: "gcj02" }));
      check();
    } catch (error) {
      await this.stop();
      throw error;
    }
  }
  async stop() {
    this.generation++;
    if (this.handler) wx.offLocationChange(this.handler);
    if (this.failure) wx.offLocationChangeError(this.failure);
    this.handler = this.failure = undefined;
    await call((o) => wx.stopLocationUpdate(o)).catch(() => {});
  }
}
export const wxScreen: ScreenPort = {
  getBrightness: () =>
    call<WechatMiniprogram.GetScreenBrightnessSuccessCallbackOption>((o) =>
      wx.getScreenBrightness(o),
    ).then((v) => v.value),
  setBrightness: (value) =>
    call<WechatMiniprogram.GeneralCallbackResult>((o) =>
      wx.setScreenBrightness({ ...o, value }),
    ).then(() => {}),
  keepScreenOn: (value) =>
    call<WechatMiniprogram.GeneralCallbackResult>((o) =>
      wx.setKeepScreenOn({ ...o, keepScreenOn: value }),
    ).then(() => {}),
};
