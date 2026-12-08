export const API_BASE_URL = 'http://127.0.0.1:8000/api/v1'
export function api<T>(method: 'GET' | 'POST', path: string, data?: object, token?: string, key?: string): Promise<T> {
  return new Promise((resolve, reject) => wx.request({
    url: API_BASE_URL + path, method, data: data as WechatMiniprogram.IAnyObject,
    timeout: 10000,
    header: {'Content-Type': 'application/json', ...(token ? {Authorization: `Bearer ${token}`} : {}), ...(key ? {'Idempotency-Key': key} : {})},
    success(response) {
      if (response.statusCode >= 200 && response.statusCode < 300) resolve(response.data as T)
      else {
        const error = response.data as {error?: {code?: string; message?: string}}
        reject(new Error(`${error.error?.code || response.statusCode}：${error.error?.message || '请求失败'}`))
      }
    },
    fail() { reject(new Error('后端连接失败。请检查本机服务、端口及当前项目的本地网络调试设置。')) },
  }))
}
