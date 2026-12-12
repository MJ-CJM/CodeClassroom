<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { api, errorMessage, formatDate, runLabel } from '../api/client'
import type { Assignment, ProgressRow, Project, Submission, SubmissionSummary } from '../api/types'

const route = useRoute()
const router = useRouter()
const assignment = ref<Assignment | null>(null)
const rows = ref<ProgressRow[]>([])
const loading = ref(true)
const error = ref('')
const filter = ref('all')
const search = ref('')
const reviewOpen = ref(false)
const reviewLoading = ref(false)
const reviewSaving = ref(false)
const reviewError = ref('')
const reviewingRow = ref<ProgressRow | null>(null)
const submissions = ref<SubmissionSummary[]>([])
const selectedSubmissionId = ref('')
const historyHasMore = ref(false)
const score = ref<number | undefined>(undefined)
const feedback = ref('')
const selectedFile = ref('')
const selected = ref<Submission | null>(null)
const files = computed(() => selected.value?.snapshot_json.nodes.filter(n => n.kind === 'file') || [])
const source = computed(() => files.value.find(n => n.path === selectedFile.value)?.content || '')
function needsHelp(row: ProgressRow) { return !!row.project?.help_requested_at && (!row.project.help_resolved_at || row.project.help_requested_at > row.project.help_resolved_at) }
const activeRows = computed(() => rows.value.filter(row => row.member_active !== false))
const stats = computed(() => ({ notStarted: activeRows.value.filter(r => !r.project).length, failing: activeRows.value.filter(r => r.consecutive_failures >= 3).length, help: activeRows.value.filter(needsHelp).length, unreviewed: activeRows.value.filter(r => r.latest_submission && !r.latest_submission.reviewed_at).length }))
const filtered = computed(() => rows.value.filter(row => {
  const query = search.value.trim().toLowerCase()
  if (query && !`${row.student.name} ${row.student.username}`.toLowerCase().includes(query)) return false
  if (filter.value === 'removed') return row.member_active === false
  if (['not_started', 'failing', 'help', 'unreviewed'].includes(filter.value) && row.member_active === false) return false
  if (filter.value === 'not_started') return !row.project
  if (filter.value === 'failing') return row.consecutive_failures >= 3
  if (filter.value === 'help') return needsHelp(row)
  if (filter.value === 'unreviewed') return !!row.latest_submission && !row.latest_submission.reviewed_at
  if (filter.value === 'submitted') return !!row.latest_submission
  return true
}))
let loadToken = 0
let reviewToken = 0
let detailToken = 0
async function load() {
  const token = ++loadToken; loading.value = true; error.value = ''
  try { const [a, progress] = await Promise.all([api<Assignment>(`/assignments/${String(route.params.id)}`), api<ProgressRow[]>(`/assignments/${String(route.params.id)}/progress`)]); if (token === loadToken) { assignment.value = a; rows.value = progress } }
  catch (failure) { if (token === loadToken) error.value = errorMessage(failure) } finally { if (token === loadToken) loading.value = false }
}
function testCount(row: ProgressRow) {
  const run = row.latest_submission?.run
  if (!run?.result_json || run.result_json.total === undefined) return '—'
  return `${run.result_json.passed ?? 0} / ${run.result_json.total}`
}
async function resolveHelp(row: ProgressRow) {
  if (!row.project) return
  try { row.project = await api<Project>(`/projects/${row.project.id}/help`, { method: 'PUT', body: { action: 'resolve' } }); ElMessage.success('已将求助标记为处理完成') }
  catch (failure) { ElMessage.error(errorMessage(failure)) }
}
async function openReview(row: ProgressRow) {
  if (!row.project) return
  const token = ++reviewToken
  reviewingRow.value = row; reviewError.value = ''; submissions.value = []; historyHasMore.value = false; selectedSubmissionId.value = ''; reviewOpen.value = true; reviewLoading.value = true
  try { const page = await api<SubmissionSummary[]>(`/projects/${row.project.id}/submissions?limit=50`); if (token !== reviewToken) return; submissions.value = page; historyHasMore.value = page.length === 50; selectedSubmissionId.value = page[0]?.id || '' }
  catch (failure) { if (token === reviewToken) reviewError.value = errorMessage(failure) } finally { if (token === reviewToken) reviewLoading.value = false }
}
async function loadEarlierHistory() {
  if (!reviewingRow.value?.project) return
  const token = reviewToken
  reviewLoading.value = true
  try { const page = await api<SubmissionSummary[]>(`/projects/${reviewingRow.value.project.id}/submissions?limit=50&offset=${submissions.value.length}`); if (token !== reviewToken) return; submissions.value.push(...page); historyHasMore.value = page.length === 50 }
  catch (failure) { reviewError.value = errorMessage(failure) } finally { reviewLoading.value = false }
}
watch(selectedSubmissionId, async id => {
  const token = ++detailToken
  selected.value = null
  if (!id) return
  reviewLoading.value = true; reviewError.value = ''
  try { const detail = await api<Submission>(`/submissions/${id}`); if (token === detailToken) selected.value = detail }
  catch (failure) { if (token === detailToken) reviewError.value = errorMessage(failure) } finally { if (token === detailToken) reviewLoading.value = false }
})
watch(selected, submission => { score.value = submission?.score ?? undefined; feedback.value = submission?.feedback || ''; selectedFile.value = submission?.snapshot_json.nodes.find(n => n.kind === 'file' && n.path.endsWith('.java'))?.path || files.value[0]?.path || '' })
async function saveReview() {
  const submission = selected.value
  if (!submission) return
  const token = reviewToken
  if (typeof score.value !== 'number' || !Number.isFinite(score.value) || score.value < 0 || score.value > 100) { reviewError.value = '请填写 0–100 分的成绩。'; return }
  reviewError.value = ''; reviewSaving.value = true
  try { const updated = await api<Submission>(`/submissions/${submission.id}/review`, { method: 'PATCH', body: { score: score.value, feedback: feedback.value } }); const index = submissions.value.findIndex(s => s.id === updated.id); if (token === reviewToken && index >= 0) { const { snapshot_json: _snapshot, ...summary } = updated; submissions.value[index] = summary; if (selected.value?.id === updated.id) selected.value = updated } ElMessage.success(`第 ${updated.number} 版提交的评分与反馈已保存`); await load() }
  catch (failure) { reviewError.value = errorMessage(failure) } finally { reviewSaving.value = false }
}
watch(() => route.params.id, load)
onMounted(load)
</script>

<template>
  <div class="page-container wide-page">
    <router-link :to="{ path: '/teacher', query: { class: assignment?.class_id, tab: 'assignments' } }" class="back-link">← 返回班级与作业</router-link>
    <div class="page-heading"><div><span class="eyebrow">作业观察与反馈</span><h1>{{ assignment?.title || '作业进度' }}</h1><p>截止 {{ formatDate(assignment?.deadline) }} · {{ assignment?.allow_late ? '允许补交' : '不接受补交' }} <el-tag v-if="assignment && !assignment.published_at" type="info" size="small">尚未发布</el-tag></p></div><el-button @click="load" :loading="loading">刷新进度</el-button></div>
    <el-alert v-if="error" :title="error" type="error" :closable="false" class="mb-16"><el-button link @click="load">重新加载</el-button></el-alert>
    <el-alert v-if="assignment?.deleted_at" title="作业在回收站中，恢复至归档后才可批改。" :closable="false" />
    <div class="stat-grid four-stats"><button class="stat-card stat-filter" :class="{ selected: filter === 'not_started' }" @click="filter = filter === 'not_started' ? 'all' : 'not_started'"><span>未领取</span><strong>{{ stats.notStarted }}</strong><small>尚未创建个人作业副本</small></button><button class="stat-card stat-filter" :class="{ selected: filter === 'failing' }" @click="filter = filter === 'failing' ? 'all' : 'failing'"><span>反复失败</span><strong>{{ stats.failing }}</strong><small>连续 3 次及以上失败</small></button><button class="stat-card stat-filter" :class="{ selected: filter === 'help' }" @click="filter = filter === 'help' ? 'all' : 'help'"><span>主动求助</span><strong>{{ stats.help }}</strong><small>等待老师提供帮助</small></button><button class="stat-card stat-filter" :class="{ selected: filter === 'unreviewed' }" @click="filter = filter === 'unreviewed' ? 'all' : 'unreviewed'"><span>待批改</span><strong>{{ stats.unreviewed }}</strong><small>最新提交尚未确认成绩</small></button></div>
    <section class="panel progress-panel"><div class="section-heading"><h2>全班学习记录 <span class="count-badge">{{ activeRows.length }} 在班</span><span v-if="rows.length > activeRows.length" class="count-badge">{{ rows.length - activeRows.length }} 已移出</span></h2><div class="toolbar"><el-input v-model="search" placeholder="搜索姓名或账号" clearable style="width: 210px" aria-label="搜索学生" /><el-select v-model="filter" style="width: 160px" aria-label="筛选学习记录"><el-option label="全部学生" value="all" /><el-option label="未领取" value="not_started" /><el-option label="反复失败" value="failing" /><el-option label="主动求助" value="help" /><el-option label="待批改" value="unreviewed" /><el-option label="已提交" value="submitted" /><el-option label="已移出 · 历史记录" value="removed" /></el-select></div></div>
      <el-table :data="filtered" v-loading="loading" empty-text="当前筛选没有学生记录。" row-key="student.id" class="progress-table"><el-table-column label="学生" fixed min-width="135"><template #default="{ row }"><strong>{{ row.student.name || row.student.username }}</strong><el-tag v-if="row.member_active === false" type="info" size="small">已移出</el-tag><small class="cell-secondary">{{ row.student.username }}</small></template></el-table-column><el-table-column label="作答 / 最近保存" min-width="145"><template #default="{ row }"><span>{{ row.latest_submission ? '已提交' : row.project?.started_at ? '已编辑' : row.project ? '已领取未修改' : '未领取' }}</span><small class="cell-secondary">开始 {{ formatDate(row.project?.started_at) }}</small><small class="cell-secondary">保存 {{ formatDate(row.project?.updated_at) }}</small></template></el-table-column><el-table-column label="最近运行" min-width="130"><template #default="{ row }"><span>{{ runLabel(row.latest_run) }}</span><small class="cell-secondary" v-if="row.latest_run">修订 {{ row.latest_run.revision }}</small><el-tag v-if="row.consecutive_failures" :type="row.consecutive_failures >= 3 ? 'danger' : 'warning'" size="small">连续失败 {{ row.consecutive_failures }} 次</el-tag></template></el-table-column><el-table-column label="最新提交 / 测试" min-width="155"><template #default="{ row }"><template v-if="row.latest_submission"><span>第 {{ row.latest_submission.number }} 版 <el-tag v-if="row.latest_submission.is_late" type="warning" size="small">迟交</el-tag></span><small class="cell-secondary">{{ formatDate(row.latest_submission.submitted_at) }}</small><small class="cell-secondary">测试通过 {{ testCount(row) }}<span v-if="row.latest_submission.run && row.latest_submission.run.status !== 'finished'"> · {{ runLabel(row.latest_submission.run) }}</span></small></template><span v-else class="muted">未提交</span></template></el-table-column><el-table-column label="求助" min-width="110"><template #default="{ row }"><template v-if="needsHelp(row)"><el-tag type="warning" size="small">请求帮助</el-tag><el-button link type="primary" v-if="!assignment?.deleted_at" @click="resolveHelp(row)">标记已处理</el-button></template><span v-else class="muted">{{ row.project?.help_resolved_at ? '已处理' : '—' }}</span></template></el-table-column><el-table-column label="批改" min-width="95"><template #default="{ row }"><el-tag v-if="row.latest_submission?.reviewed_at" type="success">{{ row.latest_submission.score }} 分</el-tag><el-tag v-else-if="row.latest_submission" type="warning">待批改</el-tag><span v-else class="muted">—</span></template></el-table-column><el-table-column label="操作" fixed="right" width="174"><template #default="{ row }"><div class="table-actions"><el-button link type="primary" :disabled="!row.project" @click="router.push(`/projects/${row.project.id}`)">查看草稿</el-button><el-button link type="primary" :disabled="!row.latest_submission" @click="openReview(row)">历史 / 批改</el-button></div></template></el-table-column></el-table><p class="muted table-note">“开始”依据首次实际修改并成功保存；测试数量对应最新正式提交。自动测试提供证据，最终成绩由教师确认。</p>
    </section>
    <section v-if="assignment?.description" class="panel assignment-instructions"><h3>作业说明</h3><p class="preserve-text">{{ assignment.description }}</p></section>
    <el-drawer v-model="reviewOpen" :title="`${reviewingRow?.student.name || reviewingRow?.student.username || ''} · 提交与批改`" size="min(960px, 96vw)" :close-on-click-modal="false"><div v-loading="reviewLoading"><el-alert v-if="reviewError" :title="reviewError" type="error" :closable="false" class="mb-16" /><el-select v-model="selectedSubmissionId" aria-label="选择提交版本" class="full-width mb-16"><el-option v-for="submission in submissions" :key="submission.id" :value="submission.id" :label="`第 ${submission.number} 版 · ${formatDate(submission.submitted_at)}${submission.is_late ? ' · 迟交' : ''}${submission.reviewed_at ? ` · ${submission.score} 分` : ' · 待批改'}`" /></el-select><el-button v-if="historyHasMore" class="mb-16" :loading="reviewLoading" @click="loadEarlierHistory">加载更早的提交</el-button><template v-if="selected"><div class="snapshot-summary"><span>冻结修订 {{ selected.snapshot_json.revision }} · {{ selected.snapshot_json.main_class }} · {{ selected.snapshot_json.toolchain }}</span><el-button link type="primary" @click="router.push(`/projects/${selected.project_id}?submission=${selected.id}`)">在工作区查看完整快照 →</el-button></div><el-tabs><el-tab-pane label="提交代码"><el-select v-model="selectedFile" class="full-width mb-16" aria-label="查看快照文件"><el-option v-for="file in files" :key="file.path" :value="file.path" :label="file.path" /></el-select><pre class="source-preview" tabindex="0">{{ source || '（空文件）' }}</pre></el-tab-pane><el-tab-pane label="测试证据"><template v-if="selected.run"><div class="result-heading"><el-tag>{{ runLabel(selected.run) }}</el-tag><span v-if="selected.run.result_json?.total !== undefined">通过 {{ selected.run.result_json.passed ?? 0 }} / {{ selected.run.result_json.total }}</span><span>对应提交第 {{ selected.number }} 版</span></div><p class="muted" v-if="selected.run.result_json?.message">{{ selected.run.result_json.message }}</p><el-collapse><el-collapse-item v-for="(result, index) in selected.run.result_json?.cases || []" :key="index" :title="`${result.name} · ${result.hidden ? '隐藏测试' : '公开样例'} · ${runLabel({status: 'finished', result_json: {verdict: result.verdict}})}`"><div class="two-columns"><div><strong>标准输入</strong><pre class="output-preview">{{ result.stdin || '（空）' }}</pre></div><div><strong>期望输出</strong><pre class="output-preview">{{ result.expected_output || '（空）' }}</pre></div></div><strong>实际输出</strong><pre class="output-preview">{{ result.stdout || '（空）' }}</pre><template v-if="result.stderr || result.compile_output"><strong>错误与编译日志</strong><pre class="output-preview error-output">{{ result.compile_output }}{{ result.stderr }}</pre></template></el-collapse-item></el-collapse><pre v-if="selected.run.result_json?.compile_output || selected.run.result_json?.stderr" class="output-preview">{{ selected.run.result_json.compile_output }}{{ selected.run.result_json.stderr }}</pre></template><el-empty v-else description="该提交没有自动测试结果，可根据代码人工批改。" :image-size="80" /></el-tab-pane></el-tabs><div class="review-form"><h3>确认第 {{ selected.number }} 版成绩</h3><p class="muted">评分与反馈仅绑定此版本，学生后续提交不会继承该成绩。</p><el-form label-position="top"><el-form-item label="成绩（0–100）" required><el-input-number v-model="score" :min="0" :max="100" :precision="0" :step="1" step-strictly aria-label="成绩" /></el-form-item><el-form-item label="给学生的反馈"><el-input v-model="feedback" type="textarea" :rows="4" placeholder="指出已经掌握的内容，以及下一步值得改进的地方。" /></el-form-item></el-form><p class="muted" v-if="selected.reviewed_at">上次批改 {{ formatDate(selected.reviewed_at) }}</p></div></template><el-empty v-else-if="!reviewLoading" description="暂时没有正式提交。" /></div><template #footer><el-button @click="reviewOpen = false">关闭</el-button><el-button type="primary" :disabled="!selected || !!assignment?.deleted_at" :loading="reviewSaving" @click="saveReview">保存评分与反馈</el-button></template></el-drawer>
  </div>
</template>
