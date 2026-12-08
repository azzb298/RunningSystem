export type RunState = 'running' | 'paused' | 'awaiting_upload' | 'completed' | 'abandoned'
export function describeState(state: RunState): string {
  const names: Record<RunState, string> = {
    running: '运动中', paused: '已暂停', awaiting_upload: '待补传（尚未计入）',
    completed: '服务端校验完成', abandoned: '已放弃',
  }
  return names[state]
}
export function timing(start: string, end: string, events: Array<{occurred_at: string; kind: string}>): {elapsed_s: number; moving_s: number} {
  const began = Date.parse(start), ended = Date.parse(end)
  if (!Number.isFinite(began) || !Number.isFinite(ended) || ended < began) throw new Error('时间范围无效')
  let pausedAt: number | undefined, paused = 0, previous = began
  for (const event of events) {
    const when = Date.parse(event.occurred_at)
    if (!Number.isFinite(when) || when < previous || when > ended) throw new Error('事件时间无效')
    previous = when
    if (event.kind === 'pause') {
      if (pausedAt !== undefined) throw new Error('重复暂停')
      pausedAt = when
    } else if (event.kind === 'resume') {
      if (pausedAt === undefined) throw new Error('非法继续')
      paused += when - pausedAt; pausedAt = undefined
    }
  }
  if (pausedAt !== undefined) paused += ended - pausedAt
  return {elapsed_s: (ended - began) / 1000, moving_s: (ended - began - paused) / 1000}
}
