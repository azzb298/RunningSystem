import { beforeEach, expect, it, vi } from 'vitest'
import { DeviceCapabilityAdapter, type ProbeResult } from '../src/adapters/device'

let api: Record<string, any>
const success = (options: any) => options.success({})
const failed = (options: any) => options.fail({errMsg: 'controlled failure'})
beforeEach(() => {
  api = {
    requirePrivacyAuthorize: vi.fn(success), authorize: vi.fn(success),
    getScreenBrightness: vi.fn(o => o.success({value: 0.72})),
    setScreenBrightness: vi.fn(success), setKeepScreenOn: vi.fn(success),
    startLocationUpdate: vi.fn(success), stopLocationUpdate: vi.fn(success),
    onLocationChange: vi.fn(), offLocationChange: vi.fn(),
    createInnerAudioContext: vi.fn(() => ({destroy: vi.fn(), play: vi.fn(), onEnded: vi.fn(), onError: vi.fn()})),
  }
  vi.stubGlobal('wx', api)
})

it('requests only foreground GCJ02 updates and restores original brightness on exit', async () => {
  const adapter = new DeviceCapabilityAdapter(), report = vi.fn(), point = vi.fn()
  await adapter.start(report, point)
  expect(api.startLocationUpdate.mock.calls[0][0].type).toBe('gcj02')
  api.onLocationChange.mock.calls[0][0]({accuracy: 9})
  expect(point).toHaveBeenCalledWith(9)
  await adapter.stop(report)
  expect(api.offLocationChange).toHaveBeenCalledWith(api.onLocationChange.mock.calls[0][0])
  expect(api.setScreenBrightness.mock.calls.map((x: any) => x[0].value)).toEqual([0.15, 0.72])
  expect(api.setKeepScreenOn.mock.calls.map((x: any) => x[0].keepScreenOn)).toEqual([true, false])
})

it('permission refusal prevents location subscription and brightness changes', async () => {
  api.authorize.mockImplementation(failed)
  await expect(new DeviceCapabilityAdapter().start(vi.fn(), vi.fn())).rejects.toThrow()
  expect(api.startLocationUpdate).not.toHaveBeenCalled()
  expect(api.setScreenBrightness).not.toHaveBeenCalled()
})

it('privacy declaration error identifies the platform issue without bypassing it', async () => {
  api.authorize.mockImplementation(o => o.fail({errMsg: 'authorize:fail api scope is not declared in the privacy agreement', errno: 112}))
  const report = vi.fn()
  await expect(new DeviceCapabilityAdapter().start(report, vi.fn())).rejects.toThrow()
  expect(report.mock.calls.some(([r]) => r.message.includes('112') && r.message.includes('隐私保护指引'))).toBe(true)
  expect(api.startLocationUpdate).not.toHaveBeenCalled()
  expect(api.setKeepScreenOn).not.toHaveBeenCalled()
})

it('screen probe works independently from location permissions and restores on stop', async () => {
  const adapter = new DeviceCapabilityAdapter(), report = vi.fn()
  api.authorize.mockImplementation(failed)
  await adapter.screenProbe(report)
  expect(api.authorize).not.toHaveBeenCalled()
  expect(api.startLocationUpdate).not.toHaveBeenCalled()
  await expect(adapter.start(report, vi.fn())).rejects.toThrow('capability_cleanup_pending')
  await adapter.stop(report)
  expect(api.setScreenBrightness.mock.calls.at(-1)[0].value).toBe(0.72)
  expect(api.setKeepScreenOn.mock.calls.at(-1)[0].keepScreenOn).toBe(false)
})

it('screen probe failure restores brightness even when screen-on fails', async () => {
  const adapter = new DeviceCapabilityAdapter(), report = vi.fn()
  api.setKeepScreenOn.mockImplementationOnce(failed)
  await expect(adapter.screenProbe(report)).rejects.toThrow('screen_probe_failed')
  expect(api.setScreenBrightness.mock.calls.at(-1)[0].value).toBe(0.72)
  expect(api.setKeepScreenOn.mock.calls.at(-1)[0].keepScreenOn).toBe(false)
})

it('startup failure restores screen settings and unsubscribes even if stopping location fails', async () => {
  api.startLocationUpdate.mockImplementation(failed)
  api.stopLocationUpdate.mockImplementation(failed)
  const rows: ProbeResult[] = []
  await expect(new DeviceCapabilityAdapter().start(r => rows.push(r), vi.fn())).rejects.toThrow()
  expect(api.offLocationChange).toHaveBeenCalled()
  expect(api.setScreenBrightness.mock.calls.at(-1)[0].value).toBe(0.72)
  expect(api.setKeepScreenOn.mock.calls.at(-1)[0].keepScreenOn).toBe(false)
  expect(rows.some(r => !r.ok && r.name === '停止定位')).toBe(true)
})

it('failed brightness restoration can be retried without skipping other cleanup', async () => {
  const adapter = new DeviceCapabilityAdapter(), rows: ProbeResult[] = []
  await adapter.start(vi.fn(), vi.fn())
  api.setScreenBrightness.mockImplementationOnce(failed)
  await adapter.stop(r => rows.push(r))
  expect(rows.some(r => !r.ok && r.name === '恢复亮度')).toBe(true)
  expect(api.setKeepScreenOn.mock.calls.at(-1)[0].keepScreenOn).toBe(false)
  await expect(adapter.start(vi.fn(), vi.fn())).rejects.toThrow('capability_cleanup_pending')
  await adapter.stop(vi.fn())
  expect(api.setScreenBrightness.mock.calls.at(-1)[0].value).toBe(0.72)
})

it('a failed keep-screen-on request never proceeds to location acquisition', async () => {
  api.setKeepScreenOn.mockImplementationOnce(failed)
  await expect(new DeviceCapabilityAdapter().start(vi.fn(), vi.fn())).rejects.toThrow()
  expect(api.startLocationUpdate).not.toHaveBeenCalled()
  expect(api.setKeepScreenOn.mock.calls.at(-1)[0].keepScreenOn).toBe(false)
})

it('local audio reports playback error and is destroyed on exit', async () => {
  const adapter = new DeviceCapabilityAdapter(), report = vi.fn()
  adapter.play(report)
  const audio = api.createInnerAudioContext.mock.results[0].value
  audio.onError.mock.calls[0][0]()
  expect(report.mock.calls[0][0].ok).toBe(false)
  expect(audio.src).toBe('/assets/probe.wav')
  await adapter.stop(report)
  expect(audio.destroy).toHaveBeenCalled()
})
