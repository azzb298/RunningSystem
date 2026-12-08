import { DeviceCapabilityAdapter, ProbeResult } from '../../adapters/device'
const adapter = new DeviceCapabilityAdapter()
// Serialize lifecycle cleanup with startup to avoid a late start after onHide.
let operations = Promise.resolve()
let visible = false
let previousPointAt: number | undefined
Page({
  data: { running: false, screenTesting: false, busy: false, count: 0, accuracy: '', interval: '', notice: '', results: [] as ProbeResult[] },
  onShow() { visible = true },
  report(result: ProbeResult) { this.setData({results: [...this.data.results, result].slice(-30)}) },
  start() {
    if (this.data.busy || this.data.running || this.data.screenTesting) return
    previousPointAt = undefined
    this.setData({busy: true, count: 0, results: [], notice: ''})
    operations = operations.then(async () => {
      if (!visible) return
      await adapter.start(result => this.report(result), accuracy => {
        if (!visible) return
        const now = Date.now()
        this.setData({count: this.data.count + 1, accuracy: `${accuracy} 米`, interval: previousPointAt ? `${now - previousPointAt} 毫秒` : '首个回调'})
        previousPointAt = now
      })
      if (!visible) await adapter.stop(result => this.report(result))
      else this.setData({running: true})
    }).catch(() => {}).finally(() => this.setData({busy: false}))
  },
  screenProbe() {
    if (this.data.busy || this.data.running || this.data.screenTesting) return
    this.setData({busy: true, notice: ''})
    operations = operations.then(async () => {
      if (!visible) return
      await adapter.screenProbe(result => this.report(result))
      if (!visible) await adapter.stop(result => this.report(result))
      else this.setData({screenTesting: true})
    }).catch(() => {}).finally(() => this.setData({busy: false}))
  },
  stop() {
    this.setData({busy: true})
    operations = operations.then(() => adapter.stop(result => this.report(result)))
      .catch(() => this.report({name: '清理失败', ok: false, message: '请手动检查设置，并再次停止重试。'}))
      .finally(() => this.setData({running: false, screenTesting: false, busy: false}))
  },
  play() { adapter.play(result => this.report(result)) },
  m1() { wx.navigateTo({url: '/pages/m1/index'}) },
  onHide() {
    visible = false
    this.setData({notice: '已离开前台，检测已停止。切出或锁屏期间可能没有采集，不补造轨迹。'})
    this.stop()
  },
  onUnload() { visible = false; this.stop() },
})
