<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { apiList, errorMessage, formatDate } from '../api/client'
import type { Project, User } from '../api/types'

const props = defineProps<{ classId: string; students: User[]; initialStudentId: string }>()
type StudentProject = Project & { student: User; assignment_title: string | null }
const router = useRouter()
const projects = ref<StudentProject[]>([])
const studentId = ref(props.initialStudentId)
const kind = ref('all')
const search = ref('')
const loading = ref(false)
const error = ref('')
const refreshedAt = ref('')
let generation = 0
let timer: ReturnType<typeof setTimeout> | undefined
let debounce: ReturnType<typeof setTimeout> | undefined
const selectedStudent = computed(() => props.students.find(s => s.id === studentId.value))

async function load(quiet = false) {
  clearTimeout(timer)
  const token = ++generation
  if (!quiet) loading.value = true
  const query = new URLSearchParams({ kind: kind.value, q: search.value.trim() })
  if (studentId.value) query.set('student_id', studentId.value)
  try {
    const result = await apiList<StudentProject>(`/classes/${props.classId}/projects?${query}`)
    if (token !== generation) return
    projects.value = result; error.value = ''; refreshedAt.value = new Date().toISOString()
  } catch (failure) {
    if (token === generation) {
      error.value = errorMessage(failure)
      if ([401, 403, 404].includes((failure as { status?: number }).status ?? 0)) projects.value = []
    }
  }
  finally {
    if (token === generation) {
      loading.value = false
      timer = setTimeout(() => { if (document.visibilityState === 'visible') void load(true); else scheduleRefresh() }, 10_000)
    }
  }
}
function scheduleRefresh() { timer = setTimeout(() => { if (document.visibilityState === 'visible') void load(true); else scheduleRefresh() }, 10_000) }
function changedFilters() { generation++; projects.value = []; error.value = ''; clearTimeout(debounce); clearTimeout(timer); debounce = setTimeout(() => void load(), 250) }
watch(() => props.classId, () => { studentId.value = ''; changedFilters() })
watch(() => props.initialStudentId, value => { studentId.value = value })
watch([studentId, kind, search], changedFilters)
void load()
onBeforeUnmount(() => { generation++; clearTimeout(timer); clearTimeout(debounce) })
</script>

<template>
  <div class="section-heading"><div><h3>{{ selectedStudent ? `${selectedStudent.name}的练习与草稿` : '全班练习与草稿' }}</h3><p class="muted">个人练习及本班作业 · 只读查看最近保存到服务器的内容</p></div><el-button :loading="loading" @click="load()">刷新列表</el-button></div>
  <div class="practice-filters">
    <el-select v-model="studentId" aria-label="筛选学生" placeholder="全部学生" clearable><el-option label="全部学生" value="" /><el-option v-for="student in students" :key="student.id" :label="`${student.name} · ${student.username}`" :value="student.id" /></el-select>
    <el-select v-model="kind" aria-label="筛选项目类型"><el-option label="全部项目" value="all" /><el-option label="个人练习" value="personal" /><el-option label="作业草稿" value="assignment" /></el-select>
    <el-input v-model="search" aria-label="搜索练习" placeholder="搜索项目、姓名或账号" clearable />
  </div>
  <el-alert v-if="error" :title="error" type="error" :closable="false" class="mb-16"><el-button link @click="load()">重试</el-button></el-alert>
  <el-table :data="projects" v-loading="loading" empty-text="当前没有符合条件的练习或草稿。" row-key="id">
    <el-table-column label="学生" min-width="140"><template #default="{ row }"><strong>{{ row.student.name }}</strong><div class="muted">{{ row.student.username }}</div></template></el-table-column>
    <el-table-column label="项目" min-width="190"><template #default="{ row }"><strong>{{ row.name }}</strong><div class="muted">修订 {{ row.revision }} · {{ row.main_class }}</div></template></el-table-column>
    <el-table-column label="类型" width="110"><template #default="{ row }"><el-tag :type="row.assignment_id ? 'info' : 'primary'" size="small">{{ row.assignment_id ? '作业草稿' : '个人练习' }}</el-tag></template></el-table-column>
    <el-table-column label="最近保存" width="145"><template #default="{ row }">{{ formatDate(row.updated_at) }}</template></el-table-column>
    <el-table-column label="操作" width="120" fixed="right"><template #default="{ row }"><el-button type="primary" link @click="router.push({ path: `/projects/${row.id}`, query: { class: classId, student: studentId } })">查看草稿 →</el-button></template></el-table-column>
  </el-table>
  <p class="muted table-note">{{ projects.length }} 个项目 · 每 10 秒自动刷新列表<span v-if="refreshedAt"> · 最近刷新 {{ formatDate(refreshedAt) }}</span>。尚未同步的本机草稿不可见。</p>
</template>

<style scoped>
.practice-filters { display: flex; flex-wrap: wrap; gap: 12px; margin: 16px 0; }
.practice-filters .el-select { width: 190px; }
.practice-filters .el-input { width: 260px; flex: 1; min-width: 190px; }
</style>
