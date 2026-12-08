export interface ProbeResult { name: string; ok: boolean; message: string }
type Reporter = (result: ProbeResult) => void
// Keep this as a plain object: DevTools' second transpilation of Error
// subclasses can introduce an unbundled @swc/runtime inheritance helper.
class DeviceCallError {
  readonly message: string
  constructor(api: string, error: unknown) {
    const result = error as {errMsg?: string; errno?: number} | undefined
    const detail = result?.errMsg || ''
    const reason = /privacy agreement/.test(detail)
      ? '当前小程序的隐私保护指引未声明位置权限；请先在平台配置，本页不会跳过授权。'
      : /auth deny|auth denied|permission denied/.test(detail)
        ? '未获得授权，请检查小程序与系统权限。'
        : /not support|unsupported/.test(detail)
          ? '当前环境不支持此能力，请在目标手机验证。'
          : '请检查当前环境、授权和账号能力后重试。'
    this.message = `${api} 调用失败${typeof result?.errno === 'number' ? `（错误码 ${result.errno}）` : ''}：${reason}`
  }
}
const call = <T>(api: string, fn: (options: {success: (value: T) => void; fail: (error: WechatMiniprogram.GeneralCallbackResult) => void}) => void) =>
  new Promise<T>((resolve, reject) => {
    try { fn({success: resolve, fail: error => reject(new DeviceCallError(api, error))}) }
    catch (error) { reject(new DeviceCallError(api, error)) }
  })

/** Foreground diagnostic only. No track upload or background recording. */
export class DeviceCapabilityAdapter {
  private brightness: number | undefined
  private lightMayBeOn = false
  private locationMayBeOn = false
  private audio?: WechatMiniprogram.InnerAudioContext
  private listener?: (event: WechatMiniprogram.OnLocationChangeListenerResult) => void

  private ensureIdle(report: Reporter): void {
    if (this.brightness !== undefined || this.lightMayBeOn || this.locationMayBeOn) {
      report({name: '待恢复设置', ok: false, message: '请先停止并重试恢复设置，再开始新检测'})
      throw new Error('capability_cleanup_pending')
    }
  }

  private async configureScreen(report: Reporter): Promise<void> {
    const original = await call<WechatMiniprogram.GetScreenBrightnessSuccessCallbackOption>('getScreenBrightness', o => wx.getScreenBrightness(o))
    this.brightness = original.value
    this.lightMayBeOn = true
    await call<unknown>('setKeepScreenOn', o => wx.setKeepScreenOn({...o, keepScreenOn: true}))
    report({name: '常亮', ok: true, message: '接口调用成功；需观察屏幕是否持续亮起'})
    await call<unknown>('setScreenBrightness', o => wx.setScreenBrightness({...o, value: 0.15}))
    report({name: '亮度', ok: true, message: '已读取原亮度并请求降低；停止时恢复'})
  }

  async screenProbe(report: Reporter): Promise<void> {
    this.ensureIdle(report)
    try { await this.configureScreen(report) }
    catch (error) {
      report({name: '屏幕检测失败', ok: false, message: error instanceof DeviceCallError ? error.message : '屏幕能力调用失败，请停止并恢复设置。'})
      await this.stop(report)
      throw new Error('screen_probe_failed')
    }
  }

  async start(report: Reporter, onPoint: (accuracy: number) => void): Promise<void> {
    this.ensureIdle(report)
    try {
      await call<unknown>('requirePrivacyAuthorize', o => wx.requirePrivacyAuthorize(o))
      await call<unknown>('authorize(scope.userLocation)', o => wx.authorize({...o, scope: 'scope.userLocation'}))
      report({name: '位置授权', ok: true, message: '用户已同意前台位置检测'})
      await this.configureScreen(report)
      this.listener = event => onPoint(event.accuracy)
      wx.onLocationChange(this.listener)
      this.locationMayBeOn = true
      await call<unknown>('startLocationUpdate', o => wx.startLocationUpdate({...o, type: 'gcj02'}))
      report({name: '前台定位', ok: true, message: '订阅成功；等待实际回调'})
    } catch (error) {
      report({name: '启动失败', ok: false, message: error instanceof DeviceCallError ? error.message : '位置检测启动失败，请停止并恢复设置。'})
      await this.stop(report)
      throw new Error('capability_start_failed')
    }
  }

  play(report: Reporter): void {
    this.audio?.destroy()
    this.audio = wx.createInnerAudioContext()
    this.audio.src = '/assets/probe.wav'
    this.audio.obeyMuteSwitch = true
    this.audio.onEnded(() => report({name: '短音频', ok: true, message: '播放结束回调；请人工确认确实听到提示音'}))
    this.audio.onError(() => report({name: '短音频', ok: false, message: '播放失败；检查静音、音量与设备限制'}))
    this.audio.play()
  }

  async stop(report: Reporter): Promise<void> {
    // Try each cleanup independently; retain failed restoration state for retry.
    this.audio?.destroy()
    this.audio = undefined
    if (this.listener) wx.offLocationChange(this.listener)
    this.listener = undefined
    const actions: Array<[string, () => Promise<void>]> = []
    if (this.locationMayBeOn) actions.push(['停止定位', async () => {
      await call<unknown>('stopLocationUpdate', o => wx.stopLocationUpdate(o)); this.locationMayBeOn = false
    }])
    if (this.brightness !== undefined) actions.push(['恢复亮度', async () => {
      await call<unknown>('setScreenBrightness', o => wx.setScreenBrightness({...o, value: this.brightness!})); this.brightness = undefined
    }])
    if (this.lightMayBeOn) actions.push(['关闭常亮', async () => {
      await call<unknown>('setKeepScreenOn', o => wx.setKeepScreenOn({...o, keepScreenOn: false})); this.lightMayBeOn = false
    }])
    for (const [name, action] of actions) {
      try { await action(); report({name, ok: true, message: '接口调用成功'}) }
      catch { report({name, ok: false, message: '恢复失败，请手动检查系统设置并重试停止'}) }
    }
  }
}
