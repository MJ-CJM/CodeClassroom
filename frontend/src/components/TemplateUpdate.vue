<script setup lang="ts">
import { computed, ref } from 'vue'
import { ElMessage } from 'element-plus'
import type { Assignment } from '../api/types'
import { formatDate } from '../api/client'
import { changes } from '../composables/templateChanges'

const props = defineProps<{ assignment: Assignment; version: number }>()
const notes = computed(() => props.assignment.corrections?.filter(n => n.version > props.version) || [])
const diff = computed(() => props.assignment.original_template
  ? changes(props.assignment.original_template, props.assignment.template_json) : [])
const files = computed(() => props.assignment.template_json.nodes.filter(n => n.kind === 'file'))
const open = ref(false)
const path = ref('')
const file = computed(() => files.value.find(f => f.path === path.value) || files.value[0])
async function copy() {
  try { await navigator.clipboard.writeText(file.value?.content || ''); ElMessage.success('文件内容已复制') }
  catch { ElMessage.warning('复制失败，请手动选择代码复制') }
}
async function download() {
  const { id, template_version } = props.assignment
  try {
    const result = await fetch(`/api/assignments/${id}/template.zip?version=${template_version}`)
    if (!result.ok) throw new Error()
    const url = URL.createObjectURL(await result.blob())
    const a = document.createElement('a')
    a.href = url; a.download = `template-v${template_version}.zip`; a.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  } catch { ElMessage.error('下载失败，请刷新确认模板版本和访问权限。') }
}
</script>
<template>
  <div v-if="notes.length" class="notice">
    <strong>模板已更新至 v{{ assignment.template_version }}</strong>
    <span>{{ notes.at(-1)?.note }}</span>
    <el-button size="small" type="primary" plain @click="open = true">查看新版模板</el-button>
    <el-drawer v-model="open" title="模板更正记录" size="min(720px, 96vw)" append-to-body>
      <p>领取时为 v{{ version }}。你的文件、提交和成绩均未更改。请按需复制新版内容。</p>
      <p v-for="note in notes" :key="note.version" class="preserve-text"><strong>v{{ note.version }} · {{ formatDate(note.created_at) }}</strong>　{{ note.note }}</p>
      <h3>与领取版相比</h3>
      <p class="preserve-text">{{ diff.join('\n') || '文件与领取版一致' }}</p>
      <div class="toolbar">
        <el-select v-if="file" :model-value="file.path" aria-label="新版文件" style="width: 245px" @change="path = $event">
          <el-option v-for="f in files" :key="f.path" :value="f.path" />
        </el-select>
        <el-button v-if="file" @click="copy">复制文件内容</el-button>
        <el-button type="primary" @click="download">下载新版 ZIP</el-button>
      </div>
      <pre class="code">{{ file?.content }}</pre>
    </el-drawer>
  </div>
</template>
<style scoped>
.notice { display:flex; align-items:center; gap:12px; background:#edf5ff; padding:10px 18px; color:#245195 }
.notice span { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; flex:1 }
.code { background:#f6f7fa; padding:16px; overflow:auto; line-height:1.6 }
</style>
