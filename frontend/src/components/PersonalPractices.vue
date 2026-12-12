<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api, apiList, errorMessage, formatDate } from '../api/client'
import type { Project } from '../api/types'
import { session } from '../session'

const router = useRouter()
const projects = ref<Project[]>([])
const loading = ref(false)
const error = ref('')
const creating = ref(false)
let generation = 0
// /projects also includes the students a teacher can inspect. This section is
// strictly the signed-in teacher's own editable, non-assignment projects.
const practices = computed(() => projects.value.filter(project => project.owner_id === session.user?.id && !project.assignment_id))
async function load() {
  const token = ++generation
  loading.value = true; error.value = ''
  try { const result = await apiList<Project>('/projects'); if (token === generation) projects.value = result }
  catch (failure) { if (token === generation) error.value = errorMessage(failure) }
  finally { if (token === generation) loading.value = false }
}
async function create() {
  if (creating.value) return
  try {
    const result = await ElMessageBox.prompt('项目名称', '新建教师练习', { inputPlaceholder: '例如：课堂演示 · 数组遍历', confirmButtonText: '创建并打开', cancelButtonText: '取消', inputValidator: value => !!value?.trim() || '请输入项目名称' })
    creating.value = true
    const project = await api<Project>('/projects', { method: 'POST', body: { name: result.value.trim() } })
    projects.value.unshift(project)
    await router.push(`/projects/${project.id}`)
  } catch (failure) { if (failure !== 'cancel' && failure !== 'close') ElMessage.error(errorMessage(failure)) }
  finally { creating.value = false }
}
async function rename(project: Project) {
  try {
    const result = await ElMessageBox.prompt('给项目换个名字，文件和历史记录会保留。', '重命名练习', { inputValue: project.name, inputValidator: value => !!value?.trim() || '请输入项目名称', confirmButtonText: '保存', cancelButtonText: '取消' })
    Object.assign(project, await api<Project>(`/projects/${project.id}`, { method: 'PATCH', body: { name: result.value.trim() } }))
  } catch (failure) { if (failure !== 'cancel' && failure !== 'close') ElMessage.error(errorMessage(failure)) }
}
async function remove(project: Project) {
  try {
    await ElMessageBox.confirm(`删除“${project.name}”后将无法从列表访问，确认继续？`, '删除个人练习', { type: 'warning', confirmButtonText: '删除项目', cancelButtonText: '取消' })
    await api<void>(`/projects/${project.id}`, { method: 'DELETE' })
    projects.value = projects.value.filter(item => item.id !== project.id)
    ElMessage.success('练习项目已删除')
  } catch (failure) { if (failure !== 'cancel' && failure !== 'close') ElMessage.error(errorMessage(failure)) }
}
onMounted(load)
onBeforeUnmount(() => { generation++ })
</script>

<template>
  <section class="content-section teacher-personal-practices" aria-label="我的教师练习">
    <div class="section-heading"><div><h2>我的练习 <span class="count-badge">{{ practices.length }}</span></h2><p class="muted section-caption">保存你的课堂演示和个人代码；与下方学生练习分开管理。</p></div><div class="toolbar"><el-button :loading="loading" @click="load">刷新练习</el-button><el-button type="primary" plain :loading="creating" @click="create">＋ 新建教师练习</el-button></div></div>
    <el-alert v-if="error" :title="error" type="error" :closable="false" class="mb-16"><el-button link @click="load">重试</el-button></el-alert>
    <div v-if="practices.length" class="practice-list"><article v-for="project in practices" :key="project.id" class="practice-row"><span class="file-symbol">{ }</span><div class="grow"><router-link :to="`/projects/${project.id}`" class="project-link">{{ project.name }}</router-link><p class="muted">最近保存 {{ formatDate(project.updated_at) }} · 修订 {{ project.revision }}</p></div><el-button @click="rename(project)">重命名</el-button><el-button text type="danger" @click="remove(project)">删除</el-button><el-button type="primary" plain @click="router.push(`/projects/${project.id}`)">打开 →</el-button></article></div>
    <p v-else-if="!loading && !error" class="muted">还没有教师个人练习，新建后可在这里重新打开。</p>
  </section>
</template>
