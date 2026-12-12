<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api, apiList, errorMessage, formatDate } from '../api/client'
import type { Assignment, Classroom, Project, SubmissionSummary } from '../api/types'
import { session } from '../session'

const router = useRouter()
const loading = ref(true)
const error = ref('')
const classes = ref<Classroom[]>([])
const assignments = ref<Assignment[]>([])
const projects = ref<Project[]>([])
const latest = ref<Record<string, SubmissionSummary>>({})
const unread = ref<Record<string, number>>({})
let unreadTimer: ReturnType<typeof setInterval> | undefined
async function loadUnread() {
  try { const rows = await api<{ class_id: string; unread_count: number }[]>('/materials/unread'); unread.value = Object.fromEntries(rows.map(row => [row.class_id, row.unread_count])) }
  catch { /* Classroom links remain usable if the notification refresh fails. */ }
}
function refreshUnread() { if (!document.hidden) void loadUnread() }
const activeClass = ref('all')
const pending = ref('')
const practiceOpen = ref(false)
const practiceName = ref('')
const creating = ref(false)
const practiceError = ref('')
const practice = computed(() => projects.value.filter(p => !p.assignment_id))
const history = ref(false)
function closed(a: Assignment) { return !!(a.archived_at || classes.value.find(c => c.id === a.class_id)?.archived_at) }
const visibleAssignments = computed(() => assignments.value.filter(a =>
  (activeClass.value === 'all' || a.class_id === activeClass.value) && closed(a) === history.value &&
  (!history.value || projectFor(a.id))))
const reviewedCount = computed(() => Object.values(latest.value).filter(s => s.reviewed_at).length)
function projectFor(id: string) { return projects.value.find(p => p.assignment_id === id) }
function submissionFor(id: string) { const project = projectFor(id); return project ? latest.value[project.id] : undefined }
function className(id: string) { return classes.value.find(c => c.id === id)?.name || '我的班级' }
async function load() {
  loading.value = true; error.value = ''
  try {
    const [c, a, p] = await Promise.all([apiList<Classroom>('/classes'), apiList<Assignment>('/assignments'), apiList<Project>('/projects')])
    classes.value = c; assignments.value = a; projects.value = p
    const results = await Promise.allSettled(p.filter(item => item.assignment_id).map(async item => ({ id: item.id, submissions: await api<SubmissionSummary[]>(`/projects/${item.id}/submissions?limit=1`) })))
    const feedback: Record<string, SubmissionSummary> = {}
    results.forEach(result => { if (result.status === 'fulfilled' && result.value.submissions[0]) feedback[result.value.id] = result.value.submissions[0] })
    latest.value = feedback
  } catch (failure) { error.value = errorMessage(failure) } finally { loading.value = false }
}
async function openAssignment(assignment: Assignment) {
  pending.value = assignment.id
  try { const project = await api<Project>(`/assignments/${assignment.id}/project`, { method: 'POST' }); await router.push(`/projects/${project.id}`) }
  catch (failure) { ElMessage.error(errorMessage(failure)) } finally { pending.value = '' }
}
async function createPractice() {
  if (!practiceName.value.trim()) { practiceError.value = '请为练习项目命名。'; return }
  creating.value = true; practiceError.value = ''
  try { const project = await api<Project>('/projects', { method: 'POST', body: { name: practiceName.value.trim() } }); practiceOpen.value = false; await router.push(`/projects/${project.id}`) }
  catch (failure) { practiceError.value = errorMessage(failure) } finally { creating.value = false }
}
async function rename(project: Project) {
  try {
    const result = await ElMessageBox.prompt('给项目换个名字，文件和历史记录会保留。', '重命名练习', { inputValue: project.name, inputValidator: value => !!value?.trim() || '请输入项目名称', confirmButtonText: '保存', cancelButtonText: '取消' })
    const updated = await api<Project>(`/projects/${project.id}`, { method: 'PATCH', body: { name: result.value.trim() } })
    Object.assign(project, updated)
  } catch (failure) { if (failure !== 'cancel' && failure !== 'close') ElMessage.error(errorMessage(failure)) }
}
async function remove(project: Project) {
  try { await ElMessageBox.confirm(`删除“${project.name}”后将无法从列表访问，确认继续？`, '删除个人练习', { type: 'warning', confirmButtonText: '删除项目', cancelButtonText: '取消' }); await api<void>(`/projects/${project.id}`, { method: 'DELETE' }); projects.value = projects.value.filter(p => p.id !== project.id); ElMessage.success('练习项目已删除') }
  catch (failure) { if (failure !== 'cancel' && failure !== 'close') ElMessage.error(errorMessage(failure)) }
}
onMounted(() => { void load(); void loadUnread(); unreadTimer = setInterval(refreshUnread, 15000); window.addEventListener('focus', refreshUnread) })
onBeforeUnmount(() => { clearInterval(unreadTimer); window.removeEventListener('focus', refreshUnread) })
</script>
<template>
  <div class="page-container">
    <div class="page-heading"><div><span class="eyebrow">我的学习空间</span><h1>你好，{{ session.user?.name || session.user?.username }}。</h1><p>从课堂作业开始，或者为自己的想法新建一个练习。</p></div><el-button type="primary" @click="practiceName = ''; practiceError = ''; practiceOpen = true">＋ 新建练习</el-button></div>
    <el-alert v-if="error" :title="error" type="error" :closable="false" class="mb-16"><el-button link @click="load">重新加载</el-button></el-alert>
    <div class="stat-grid"><div class="stat-card"><span>我的班级</span><strong>{{ classes.length }}</strong><small>与你一起学习的课堂</small></div><div class="stat-card"><span>课堂作业</span><strong>{{ assignments.length }}</strong><small>每次尝试都保留记录</small></div><div class="stat-card"><span>最新提交已批改</span><strong>{{ reviewedCount }}</strong><small>查看老师给你的反馈</small></div></div>
    <section class="content-section" v-if="classes.length" aria-label="课堂资料入口"><div class="section-heading"><div><h2>课堂资料</h2><p class="muted section-caption">老师刚分享的 Tips、笔记与案例代码，都在班级资料中。</p></div></div><div class="class-material-links"><router-link v-for="classroom in classes" :key="classroom.id" :to="`/classes/${classroom.id}/materials`" class="panel class-material-link"><span class="file-symbol">≡</span><div class="grow"><strong>{{ classroom.name }}</strong><p class="muted">{{ unread[classroom.id] ? `${unread[classroom.id]} 份资料未读` : '查看课堂 Tips、笔记和案例' }}</p></div><el-tag v-if="unread[classroom.id]" type="warning">{{ unread[classroom.id] }} 未读</el-tag><span>查看资料 →</span></router-link></div></section>
    <section class="content-section"><div class="section-heading"><h2>课堂作业 <span class="count-badge">{{ assignments.length }}</span></h2><div class="toolbar"><el-select v-model="activeClass" aria-label="按班级筛选作业" style="width: 190px"><el-option label="全部班级" value="all" /><el-option v-for="classroom in classes" :key="classroom.id" :label="classroom.name" :value="classroom.id" /></el-select><el-button @click="load" :loading="loading">刷新</el-button></div></div>
      <el-radio-group v-model="history" class="mb-16" aria-label="作业状态"><el-radio-button :value="false">当前</el-radio-button><el-radio-button :value="true">历史</el-radio-button></el-radio-group>
      <el-skeleton :loading="loading" animated :rows="5"><div v-if="visibleAssignments.length" class="assignment-grid"><article v-for="assignment in visibleAssignments" :key="assignment.id" class="assignment-card"><div class="card-topline"><span class="class-label">{{ className(assignment.class_id) }}</span><el-tag v-if="history" type="info" size="small">{{ assignment.deleted_at ? '老师已撤下' : '已归档' }} · 只读</el-tag><el-tag v-else-if="submissionFor(assignment.id)?.reviewed_at" type="success" size="small">已批改</el-tag><el-tag v-else-if="submissionFor(assignment.id)" size="small">待批改</el-tag><el-tag v-else-if="projectFor(assignment.id)?.started_at" type="warning" size="small">已开始</el-tag><el-tag v-else type="info" size="small">未开始</el-tag></div><h3>{{ assignment.title }}</h3><p class="assignment-description">{{ assignment.description || '打开作业，阅读要求并开始编写代码。' }}</p><div class="deadline">截止 {{ formatDate(assignment.deadline) }}<span v-if="assignment.deadline"> · {{ assignment.allow_late ? '允许补交' : '不接受补交' }}</span></div><div v-if="submissionFor(assignment.id)?.reviewed_at" class="feedback-preview"><strong>教师反馈 <span>{{ submissionFor(assignment.id)?.score }} 分</span></strong><p>{{ submissionFor(assignment.id)?.feedback || '老师已完成批改。' }}</p></div><div v-else-if="submissionFor(assignment.id)" class="submission-preview">已提交第 {{ submissionFor(assignment.id)?.number }} 版 · {{ formatDate(submissionFor(assignment.id)?.submitted_at) }}<el-tag v-if="submissionFor(assignment.id)?.is_late" type="warning" size="small">迟交</el-tag></div><div class="card-footer"><span>Java 17 · 多文件项目</span><el-button type="primary" plain :loading="pending === assignment.id" @click="openAssignment(assignment)">{{ history ? '查看历史' : projectFor(assignment.id) ? '进入工作区' : '开始作答' }} →</el-button></div></article></div><el-empty v-else  :description="history ? '还没有已领取的历史作业。' : '当前没有开放的作业。'" :image-size="100" /></el-skeleton>
    </section>
    <section class="content-section"><div class="section-heading"><div><h2>个人练习 <span class="count-badge">{{ practice.length }}</span></h2><p class="muted section-caption">自由练习与探索；任课教师可只读查看，方便课堂指导。</p></div></div><div v-if="practice.length" class="practice-list"><article v-for="project in practice" :key="project.id" class="practice-row"><span class="file-symbol">{ }</span><div class="grow"><router-link :to="`/projects/${project.id}`" class="project-link">{{ project.name }}</router-link><p class="muted">最近保存 {{ formatDate(project.updated_at) }} · 修订 {{ project.revision }}</p></div><el-button @click="rename(project)">重命名</el-button><el-button text type="danger" @click="remove(project)">删除</el-button><el-button type="primary" plain @click="router.push(`/projects/${project.id}`)">打开 →</el-button></article></div><div v-else class="empty-practice"><span class="file-symbol">{ }</span><div><h3>给一个新想法留个位置</h3><p class="muted">新建个人练习，保存、运行你的 Java 程序。</p></div><el-button @click="practiceName = ''; practiceError = ''; practiceOpen = true">新建练习</el-button></div></section>
    <el-dialog v-model="practiceOpen" title="新建个人练习" width="440px"><el-alert v-if="practiceError" :title="practiceError" type="error" :closable="false" class="mb-16" /><el-form label-position="top" @submit.prevent="createPractice"><el-form-item label="项目名称"><el-input v-model="practiceName" placeholder="例如：我的第一个 Java 程序" maxlength="100" @keyup.enter="createPractice" /></el-form-item></el-form><p class="muted">自动创建 src/Main.java。由你编辑，任课教师可只读查看代码和运行记录。</p><template #footer><el-button @click="practiceOpen = false">取消</el-button><el-button type="primary" :loading="creating" @click="createPractice">创建并打开</el-button></template></el-dialog>
  </div>
</template>

<style scoped>
.class-material-links{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:14px}.class-material-link{display:flex;gap:16px;align-items:center;padding:20px;color:var(--cc-text,#333)}.class-material-link:hover{border-color:var(--cc-selected-border,#bdc9e2)}.class-material-link p{margin:7px 0 0;font-size:12px}.class-material-link>span:last-child{font-size:12px;color:var(--cc-primary,#3e5faf);white-space:nowrap}
</style>
