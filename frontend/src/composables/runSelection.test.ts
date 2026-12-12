import { describe, expect, it, vi } from 'vitest'
import { useRunSelection } from './runSelection'
import type { Run } from './workspaceTypes'

const summary = (id: string): Run => ({ id, project_id: 'project', submission_id: null, mode: 'manual', status: 'finished', revision: 1, created_at: '2026-10-10T00:00:00Z', result_json: { verdict: 'accepted' } })
const detail = (id: string): Run => ({ ...summary(id), result_json: { verdict: 'accepted', stdout: `output ${id}\n`, compile_output: '' } })

describe('historical run evidence', () => {
  it('retrieves output absent from completed run summaries, including when revisiting a run', async () => {
    const fetchDetail = vi.fn(async (id: string) => detail(id))
    const selected = useRunSelection(fetchDetail)
    await selected.select(summary('latest'))
    expect(selected.run.value?.result_json?.stdout).toBe('output latest\n')
    await selected.select(summary('earlier'))
    expect(selected.run.value?.result_json?.stdout).toBe('output earlier\n')
    await selected.select(summary('latest'))
    expect(fetchDetail).toHaveBeenCalledTimes(3)
  })

  it('ignores an older selection that returns after the student switches runs', async () => {
    let finish!: (run: Run) => void
    const selected = useRunSelection(id => id === 'slow' ? new Promise(resolve => { finish = resolve }) : Promise.resolve(detail(id)))
    const earlier = selected.select(summary('slow'))
    await selected.select(summary('chosen'))
    finish(detail('slow')); await earlier
    expect(selected.run.value?.id).toBe('chosen')
    expect(selected.run.value?.result_json?.stdout).toBe('output chosen\n')
  })

  it('clears pending evidence when leaving the project and shows retryable fetch failures', async () => {
    let finish!: (run: Run) => void
    const selected = useRunSelection(() => new Promise(resolve => { finish = resolve }))
    const pending = selected.select(summary('old-project'))
    selected.reset(); finish(detail('old-project')); await pending
    expect(selected.run.value).toBeNull()
    expect(selected.loading.value).toBe(false)

    const failed = useRunSelection(async () => { throw new Error('网络中断') })
    await failed.select(summary('retry'))
    expect(failed.error.value).toBe('网络中断')
    expect(failed.loading.value).toBe(false)
  })

  it('uses full submission or creation responses without another request', async () => {
    const fetchDetail = vi.fn(async (id: string) => detail(id))
    const selected = useRunSelection(fetchDetail)
    await selected.select(detail('created'), true)
    expect(selected.run.value?.result_json?.stdout).toBe('output created\n')
    expect(fetchDetail).not.toHaveBeenCalled()
  })
})
