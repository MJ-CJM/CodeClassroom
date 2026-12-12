import { ref, shallowRef } from 'vue'
import { errorMessage } from '../api/client'
import type { Run } from './workspaceTypes'

/** Lists contain summaries. Always fetch a detail before displaying historical output. */
export function useRunSelection(fetchDetail: (id: string) => Promise<Run>) {
  const run = shallowRef<Run | null>(null)
  const loading = ref(false)
  const error = ref('')
  let selection = 0

  function reset() {
    selection++
    run.value = null; loading.value = false; error.value = ''
  }

  async function select(record: Run | null, isDetail = false) {
    const token = ++selection
    run.value = record; error.value = ''; loading.value = !!record && !isDetail
    if (!record || isDetail) return
    try {
      const detail = await fetchDetail(record.id)
      if (selection === token) run.value = detail
    } catch (failure) {
      if (selection === token) error.value = errorMessage(failure)
    } finally {
      if (selection === token) loading.value = false
    }
  }

  return { run, loading, error, select, reset }
}
