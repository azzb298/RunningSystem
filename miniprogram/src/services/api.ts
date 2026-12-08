import { API_BASE_URL } from "../dev/api";
import { uuid } from "./types";
type Session = {
  access_token: string;
  subject_id: string;
  expires_at: string;
  mock: boolean;
};
export function session(): Session | undefined {
  return wx.getStorageSync("session:v2") || undefined;
}
export function request<T>(
  method: string,
  path: string,
  data?: unknown,
  key?: string,
): Promise<T> {
  return new Promise((resolve, reject) =>
    wx.request({
      url: API_BASE_URL + path,
      method: method as "GET",
      data: data as WechatMiniprogram.IAnyObject,
      timeout: 25000,
      header: {
        "Content-Type": "application/json",
        ...(session()
          ? { Authorization: "Bearer " + session()!.access_token }
          : {}),
        ...(key ? { "Idempotency-Key": key } : {}),
      },
      success(r) {
        if (r.statusCode >= 200 && r.statusCode < 300) resolve(r.data as T);
        else {
          const e = r.data as { error?: { message: string; code: string } };
          if (r.statusCode === 401) wx.removeStorageSync("session:v2");
          reject(
            new Error(
              (e.error?.code || r.statusCode) +
                "：" +
                (e.error?.message || "请求失败"),
            ),
          );
        }
      },
      fail() {
        reject(
          new Error("网络不可用，请检查本地服务。已保存的运动数据仍保留。"),
        );
      },
    }),
  );
}
export async function login() {
  if (session() && Date.parse(session()!.expires_at) > Date.now() + 60000)
    return session()!;
  const health = await request<{ auth_mode: string }>("GET", "/health/live");
  let data: Session;
  if (health.auth_mode === "mock") {
    let subject = wx.getStorageSync("mock_subject:v2");
    if (!subject) {
      subject = "device_" + uuid();
      wx.setStorageSync("mock_subject:v2", subject);
    }
    data = await request("POST", "/auth/mock", { mock_subject: subject });
  } else {
    const code = await new Promise<string>((resolve, reject) =>
      wx.login({
        success: (r) => resolve(r.code),
        fail: () => reject(new Error("微信登录未成功")),
      }),
    );
    data = await request("POST", "/auth/wechat", { code });
  }
  wx.setStorageSync("session:v2", data);
  return data;
}
export async function logout() {
  await request("POST", "/auth/logout");
  wx.removeStorageSync("session:v2");
}
export async function cachedCatalog<T>(
  path: string,
): Promise<{ value: T; offline: boolean }> {
  const key = "catalog:v2:" + (session()?.subject_id || "public") + ":" + path;
  try {
    const value = await request<T>("GET", path);
    wx.setStorageSync(key, { at: Date.now(), value });
    return { value, offline: false };
  } catch (error) {
    const saved = wx.getStorageSync(key) as
      { at: number; value: T } | undefined;
    if (saved && Date.now() - saved.at <= 86400000 && Date.now() >= saved.at)
      return { value: saved.value, offline: true };
    throw error;
  }
}
export function message(error: unknown): string {
  return error instanceof Error ? error.message : "操作未成功，请重试";
}
export function toast(error: unknown) {
  wx.showToast({
    title: message(error).slice(0, 70),
    icon: "none",
    duration: 3000,
  });
}
export function km(n: number) {
  return (n / 1000).toFixed(2);
}
export function duration(n: number) {
  const s = Math.max(0, Math.floor(n));
  return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
}
export function pace(n: number | null | undefined) {
  return n ? duration(n) : "—";
}
