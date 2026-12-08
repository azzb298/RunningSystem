import {api, API_BASE_URL} from '../../dev/api'
import {describeState, RunState, timing} from '../../dev/contract'
import {replayCases} from '../../dev/fixtures.generated'

type Row = {name: string; ok: boolean; message: string}
type Run = {id: string; state: RunState; statistics: {effective_distance_m: number; elapsed_s: number; moving_s: number; lap_count: number} | null; decision: {status: string; credited: boolean} | null}
type Finish = {run: Run; missing_points: {ranges: number[][]; missing_count: number}}
function uuid(): string {
  return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, c => {
    const n = Math.floor(Math.random() * 16)
    return (c === 'x' ? n : (n & 3) | 8).toString(16)
  })
}
let token: string | undefined, active: Run | undefined
Page({
  data: {busy: false, apiBase: API_BASE_URL, rows: [] as Row[], notice: '', runId: '', result: ''},
  record(name: string, ok: boolean, message: string) { this.setData({rows: [...this.data.rows, {name, ok, message}]}) },
  async replay() {
    if (this.data.busy) return
    if (active) { this.setData({notice: '请先放弃本次未完成的模拟会话，再开始新的回放。'}); return }
    if (wx.getDeviceInfo().platform !== 'devtools') {
      this.setData({notice: '本回放入口仅用于开发者工具连接本机后端；手机需先配置可访问的测试 HTTPS 服务。'})
      return
    }
    this.setData({busy: true, rows: [], notice: '', result: '', runId: ''})
    try {
      const health = await api<{auth_mode: string; stage: string}>('GET', '/health/live')
      if (health.auth_mode !== 'mock') throw new Error('本页只允许开发 mock 身份环境')
      this.record('后端连接', true, `已连接 ${health.stage} · mock 开发环境`)
      const auth = await api<{access_token: string; mock: boolean}>('POST', '/auth/mock', {mock_subject: `m1_replay_${Date.now()}_${Math.floor(Math.random() * 10000)}`})
      if (!auth.mock) throw new Error('身份环境标记不一致')
      token = auth.access_token
      const schools = await api<{items: Array<{id: string; name: string; is_demo: boolean}>}>('GET', '/schools')
      const school = schools.items.find(s => s.is_demo && s.name === 'DEMO 虚构校园 A')
      if (!school) throw new Error('请先按 README 迁移数据库并运行 demo seed')
      await api('POST', '/me/profile:update', {school_id: school.id}, token)
      const venues = await api<{items: Array<{id: string; is_demo: boolean; school_id: string}>}>('GET', `/venues?school_id=${school.id}`)
      const venue = venues.items.find(v => v.is_demo)
      const plans = await api<{items: Array<{latest_version: {id: string} | null}>}>('GET', '/campus-plans', undefined, token)
      const version = plans.items[0]?.latest_version
      if (!venue || !version) throw new Error('缺少 demo 场地或校园计划版本')
      this.record('演示资料', true, '仅使用 DEMO 虚构校园及模拟轨迹；没有学校真实成绩')
      const began = Date.now() - 40000
      const startedAt = new Date(began).toISOString(), endedAt = new Date(began + 40000).toISOString()
      active = await api<Run>('POST', '/runs', {client_uuid: uuid(), mode: 'campus', started_at: startedAt, venue_id: venue.id, plan_version_id: version.id}, token, `begin:${uuid()}`)
      this.setData({runId: active.id})
      const path = `/runs/${active.id}`
      const points = replayCases.square.points.map(p => ({seq: p.seq, collected_at: new Date(began + p.offset_s * 1000).toISOString(), latitude: p.latitude, longitude: p.longitude, accuracy: p.accuracy}))
      await api('POST', `${path}/points:batch`, {points: [points[2], points[0], points[1], points[0]]}, token)
      this.record('乱序与重复点', true, '上传序号 3、1、2、1，服务端去重确认')
      const finishBody = {ended_at: endedAt, last_point_seq: 5, last_event_seq: 0}
      const finishKey = `finish:${uuid()}`
      const pending = await api<Finish>('POST', `${path}/finish`, finishBody, token, finishKey)
      if (pending.run.state !== 'awaiting_upload' || pending.missing_points.missing_count !== 2) throw new Error('待补传状态或缺口与契约不一致')
      this.record('缺尾点结束', true, `${describeState(pending.run.state)} · 缺少序号 4 至 5`)
      await api('POST', `${path}/points:batch`, {points: [points[4], points[3]]}, token)
      const completed = await api<Finish>('POST', `${path}/finish`, finishBody, token, finishKey)
      active = completed.run
      const again = await api<Finish>('POST', `${path}/finish`, finishBody, token, finishKey)
      const stats = completed.run.statistics
      if (!stats || Math.abs(stats.effective_distance_m - 200) > 0.1 || stats.lap_count !== 1) throw new Error('轨迹回放结果与独立样本不一致')
      const local = timing(startedAt, endedAt, [])
      if (local.elapsed_s !== stats.elapsed_s || local.moving_s !== stats.moving_s) throw new Error('客户端与服务端计时口径不一致')
      this.record('计算与计圈', true, `${stats.effective_distance_m.toFixed(2)} 米 · ${stats.lap_count} 圈 · 经过 ${stats.elapsed_s} 秒 / 运动 ${stats.moving_s} 秒`)
      const progress = await api<{items: Array<{credited_runs: number}>}>('GET', '/me/task-progress', undefined, token)
      if (again.run.id !== completed.run.id || !again.run.decision?.credited || progress.items[0]?.credited_runs !== 1) throw new Error('重复结束或计入结果异常')
      this.record('幂等与计入', true, '重复结束返回同一记录，本演示账号只计入 1 次')
      const heat = await api<{active_sample_count: number; relative_level: null; sample_status: string}>('GET', `/venues/${venue.id}/heat`)
      this.record('样本热度', true, `当前小程序样本 ${heat.active_sample_count} · ${heat.sample_status}；相对热度未校准，0 不代表无人`)
      active = undefined
      this.setData({result: 'M1 服务端回放通过。以上为模拟轨迹与开发身份，不代表真机定位或校园成绩。'})
    } catch (error) {
      if (active?.state === 'completed' || active?.state === 'abandoned') active = undefined
      this.record('回放未完成', false, error instanceof Error ? error.message : '请检查后端状态')
      this.setData({notice: active ? '本次模拟会话可能尚未结束，可点击放弃后重新回放。' : '未完成的步骤保留为未通过。'})
    } finally { this.setData({busy: false}) }
  },
  async abandon() {
    if (!active || !token || this.data.busy) return
    this.setData({busy: true})
    try {
      await api('POST', `/runs/${active.id}/abandon`, {reason: '用户在开发调试页放弃模拟回放'}, token)
      active = undefined
      this.setData({notice: '已放弃本次模拟会话。'})
    } catch { this.setData({notice: '放弃请求未成功，请保留会话 ID 检查后端状态。'}) }
    finally { this.setData({busy: false}) }
  },
  device() { wx.navigateTo({url: '/pages/capability/index'}) },
})
