<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { ElMessageBox } from 'element-plus'
import { api, errorMessage, runLabel } from '../api/client'
import type { Project, ProjectTemplate, Run, Snapshot, TestCase } from '../api/types'

const props = defineProps<{ classId: string; template: () => ProjectTemplate; tests: TestCase[]; allowImport: boolean }>()
const emit = defineEmits<{ imported: [snapshot: Snapshot] }>()
const sources = ref<Project[]>([])
const source = ref('')
const stdin = ref('')
const sample = ref('')
const busy = ref(false)
const error = ref('')
const result = ref('')
let disposed = false
onBeforeUnmount(() => { disposed = true })
onMounted(async () => {
  try { sources.value = await api<Project[]>('/teacher/my-sources') }
  catch (e) { error.value = errorMessage(e) }
})

async function importProject() {
  try {
    const snapshot = await api<Snapshot>(`/teacher/my-sources/${source.value}`)
    await ElMessageBox.confirm('只替换编辑中的模板。请检查是否包含答案或私人文件。\n' +
      snapshot.nodes.map(n => n.path).join('\n'), '从我的练习生成模板', { confirmButtonText: '使用这些文件', cancelButtonText: '取消', customClass: 'assignment-preview' })
    if (!disposed) emit('imported', snapshot)
  } catch (e) { if (e !== 'cancel' && e !== 'close') error.value = errorMessage(e) }
}

function normalize(text: string) { return text.replace(/\r\n?/g, '\n').replace(/\n+$/, '') }
async function trial() {
  busy.value = true; error.value = ''; result.value = ''
  try {
    const input = stdin.value
    const test = props.tests.find(t => t.id === sample.value)
    const expected = test?.expected_output
    const saved = source.value ? await api<Snapshot>(`/teacher/my-sources/${source.value}`) : null
    const label = saved ? `${sources.value.find(s => s.id === source.value)?.name} · 修订 ${saved.revision}` : '当前模板快照'
    let run = await api<Run>(`/classes/${props.classId}/template-trials`, {
      method: 'POST', body: { template_json: saved || props.template(), stdin: input, idempotency_key: crypto.randomUUID() },
    })
    for (let i = 0; !disposed && !['finished', 'platform_error'].includes(run.status); i++) {
      if (i > 130) throw new Error('等待试跑超时，请稍后重试。')
      result.value = label + ' · ' + runLabel(run)
      await new Promise(resolve => setTimeout(resolve, 1000))
      if (disposed) return
      run = await api<Run>(`/runs/${run.id}`)
    }
    const r = run.result_json
    let status = runLabel(run)
    if (expected !== undefined && r?.verdict === 'success') {
      status = normalize(r.stdout || '') === normalize(expected) ? '样例通过' : '输出与样例不符'
    }
    result.value = [label + ' · ' + status, r?.compile_output, r?.message, r?.stdout, r?.stderr].filter(Boolean).join('\n')
  } catch (e) { error.value = errorMessage(e) } finally { busy.value = false }
}
</script>
<template>
  <section class="trial">
    <div class="toolbar">
      <el-select v-model="source" aria-label="试跑代码来源" style="width:235px" :disabled="busy">
        <el-option label="当前模板（含未保存修改）" value="" />
        <el-option v-for="p in sources" :key="p.id" :value="p.id" :label="(p.assignment_id ? '教师作答 · ' : '个人练习 · ') + p.name + ' · r' + p.revision" />
      </el-select>
      <el-button v-if="allowImport && source" :disabled="busy" @click="importProject">从我的练习生成模板</el-button>
      <el-select v-if="tests.length" v-model="sample" aria-label="试跑样例" style="width:170px" :disabled="busy" @change="stdin = tests.find(t => t.id === sample)?.stdin || ''">
        <el-option value="" label="自定义输入" />
        <el-option v-for="t in tests" :key="t.id" :value="t.id" :label="(t.hidden ? '隐藏 · ' : '') + t.name" />
      </el-select>
      <el-button type="primary" plain :loading="busy" @click="trial">{{ source ? '试跑已保存解答' : '试跑当前模板' }}</el-button>
    </div>
    <el-input v-model="stdin" type="textarea" placeholder="标准输入（可留空）" :disabled="busy" @input="sample = ''" />
    <p class="muted">试跑结果仅自己可见，使用点击时的代码和输入。修改后请重新试跑。</p>
    <el-alert v-if="error" type="error" :title="error" :closable="false" />
    <pre v-if="result" role="status">{{ result }}</pre>
  </section>
</template>
<style scoped>
.trial { margin: 12px 0; display:grid; gap:10px }
.trial pre { overflow:auto; max-height:240px; padding:14px; background:#edf5ff; border-radius:8px }
.trial p, .trial pre { margin:0 }
</style>
