import {expect, it} from 'vitest'
import {describeState, timing} from '../src/dev/contract'
import {replayCases} from '../src/dev/fixtures.generated'

for (const name of ['square', 'paused'] as const) {
  it(`interprets the shared ${name} timing contract in UTC`, () => {
    const sample = replayCases[name], start = Date.parse('2026-11-26T02:00:00Z')
    const events = sample.events.map(e => ({occurred_at: new Date(start + e.offset_s * 1000).toISOString(), kind: e.kind}))
    expect(timing(new Date(start).toISOString(), new Date(start + sample.end_offset_s * 1000).toISOString(), events)).toEqual({elapsed_s: sample.expected.elapsed_s, moving_s: sample.expected.moving_s})
  })
}
it('distinguishes a locally ended pending upload from a completed server record', () => {
  expect(describeState(replayCases.offline_finish.expected_state)).toContain('尚未计入')
  expect(describeState('completed')).toContain('服务端校验')
})
it('rejects timer sequences that resume without a preceding pause', () => {
  expect(() => timing('2026-11-26T02:00:00Z', '2026-11-26T02:01:00Z', [{kind: 'resume', occurred_at: '2026-11-26T02:00:30Z'}])).toThrow()
})
