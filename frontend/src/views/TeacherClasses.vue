<script setup lang="ts">
import { PASSWORD_LENGTH_MESSAGE, validNewPassword } from '../passwordPolicy'
import { computed, onMounted, reactive, ref, watch, onBeforeUnmount } from 'vue'
import { session } from '../session'
import TemplateTrial from '../components/TemplateTrial.vue'
import { changes } from '../composables/templateChanges'
import { useRoute, useRouter, onBeforeRouteLeave } from 'vue-router'
import TeacherPractices from '../components/TeacherPractices.vue'
import PersonalPractices from '../components/PersonalPractices.vue'
import StudentPasswordReset from '../components/StudentPasswordReset.vue'
import ClassMaterials from '../components/ClassMaterials.vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api, apiList, chinaDateInput, errorMessage, formatDate } from '../api/client'
import type { Assignment, Classroom, ProjectTemplate, TemplateNode, TestCase, User } from '../api/types'

const router = useRouter()
const route = useRoute()
const classes = ref<Classroom[]>([])
const selectedId = ref(String(route.query.class || ''))
const practiceStudentId = ref(String(route.query.student || ''))
const selectedClass = computed(() => classes.value.find(c => c.id === selectedId.value))
const assignments = ref<Assignment[]>([])
const students = ref<User[]>([])
const loading = ref(false)
const detailLoading = ref(false)
const error = ref('')
const classDialog = ref(false)
const className = ref('')
const classSaving = ref(false)
const classError = ref('')
const studentDialog = ref(false)
const studentMode = ref<'new' | 'existing'>('new')
const studentForm = reactive({ username: '', name: '', password: '' })
const studentSaving = ref(false)
const studentError = ref('')
const activeTab = ref(['practices', 'materials', 'students'].includes(String(route.query.tab)) ? String(route.query.tab) : 'assignments')
const pendingAssignment = ref('')
const editorOpen = ref(false)
const editingId = ref('')
const published = ref(false)
const saving = ref(false)
const editorError = ref('')
const editorTab = ref('basics')
const selectedNode = ref(1)
const form = reactive({ title: '', description: '', deadline: '', allow_late: true, source_root: 'src', main_class: 'Main', nodes: [] as TemplateNode[], tests: [] as TestCase[] })
const activeNode = computed(() => form.nodes[selectedNode.value])
const defaultSource = 'public class Main {\n    public static void main(String[] args) {\n        System.out.println("Hello, classroom!");\n    }\n}\n'
let detailRequest = 0
async function load() {
  loading.value = true; error.value = ''
  try { classes.value = await apiList<Classroom>('/classes'); if (!classes.value.some(c => c.id === selectedId.value)) selectedId.value = classes.value[0]?.id || ''; await loadDetails() }
  catch (failure) { error.value = errorMessage(failure) } finally { loading.value = false }
}
async function loadDetails() {
  const id = selectedId.value; const token = ++detailRequest
  if (!id || assignments.value.some(a => a.class_id !== id)) { assignments.value = []; students.value = [] }
  if (!id) return
  detailLoading.value = true; error.value = ''
  try { const [a, s] = await Promise.all([apiList<Assignment>(`/classes/${id}/assignments`), apiList<User>(`/classes/${id}/students`)]); if (token === detailRequest) { assignments.value = a; students.value = s; if (!s.some(student => student.id === practiceStudentId.value)) practiceStudentId.value = '' } }
  catch (failure) { if (token === detailRequest) error.value = errorMessage(failure) } finally { if (token === detailRequest) detailLoading.value = false }
}
async function createClass() {
  if (!className.value.trim()) { classError.value = '请输入班级名称。'; return }
  classSaving.value = true; classError.value = ''
  try { const classroom = await api<Classroom>('/classes', { method: 'POST', body: { name: className.value.trim() } }); classes.value.unshift(classroom); selectedId.value = classroom.id; classDialog.value = false; await loadDetails(); ElMessage.success('班级已创建') }
  catch (failure) { classError.value = errorMessage(failure) } finally { classSaving.value = false }
}
async function renameClass() {
  const classroom = selectedClass.value; if (!classroom) return
  try { const result = await ElMessageBox.prompt('班级名称', '重命名班级', { inputValue: classroom.name, inputValidator: value => !!value?.trim() || '请输入名称', confirmButtonText: '保存', cancelButtonText: '取消' }); Object.assign(classroom, await api<Classroom>(`/classes/${classroom.id}`, { method: 'PATCH', body: { name: result.value.trim() } })) }
  catch (failure) { if (failure !== 'cancel' && failure !== 'close') ElMessage.error(errorMessage(failure)) }
}
async function archiveClass() {
  const classroom = selectedClass.value; if (!classroom) return
  const archived = !classroom.archived_at
  try { await ElMessageBox.confirm(archived ? '归档后停止新的作答，历史代码与提交会保留。' : '恢复后学生可以继续按作业规则作答。', archived ? '归档班级' : '恢复班级', { confirmButtonText: '确认', cancelButtonText: '取消', type: 'warning' }); Object.assign(classroom, await api<Classroom>(`/classes/${classroom.id}`, { method: 'PATCH', body: { archived } })); ElMessage.success(archived ? '班级已归档' : '班级已恢复') }
  catch (failure) { if (failure !== 'cancel' && failure !== 'close') ElMessage.error(errorMessage(failure)) }
}
async function tryAssignment(assignment: Assignment) {
  if (assignment.archived_at || selectedClass.value?.archived_at) return
  pendingAssignment.value = assignment.id
  try {
    const project = await api<{ id: string }>(`/assignments/${assignment.id}/project`, { method: 'POST' })
    await router.push({ path: `/projects/${project.id}`, query: { class: assignment.class_id, tab: 'assignments' } })
  } catch (failure) { ElMessage.error(errorMessage(failure)) }
  finally { pendingAssignment.value = '' }
}
function openStudent() { Object.assign(studentForm, { username: '', name: '', password: '' }); studentError.value = ''; studentMode.value = 'new'; studentDialog.value = true }
async function addStudent() {
  studentError.value = ''
  if (!studentForm.username.trim()) { studentError.value = '请输入准确账号。'; return }
  if (studentMode.value === 'new' && !validNewPassword(studentForm.password)) { studentError.value = PASSWORD_LENGTH_MESSAGE; return }
  studentSaving.value = true
  const creatingAccount = studentMode.value === 'new'
  try { await api<User>(`/classes/${selectedId.value}/students`, { method: 'POST', body: creatingAccount ? { mode: 'create', username: studentForm.username.trim(), name: studentForm.name.trim() || studentForm.username.trim(), password: studentForm.password } : { mode: 'existing', username: studentForm.username.trim() } }); studentDialog.value = false; studentForm.password = ''; await loadDetails(); ElMessage.success(creatingAccount ? '学生账号已创建并加入班级，请告知学生初始密码。' : '已有学生账号已加入班级，继续使用原密码。') }
  catch (failure) { studentError.value = errorMessage(failure) } finally { studentSaving.value = false }
}
async function removeStudent(student: User) {
  try { await ElMessageBox.confirm(`移出 ${student.name || student.username} 后，对应作业访问将立即撤销。历史代码和提交保留，学生的其他班级和个人练习不受影响。`, '移出学生', { type: 'warning', confirmButtonText: '移出班级', cancelButtonText: '取消' }); await api<void>(`/classes/${selectedId.value}/students/${student.id}`, { method: 'DELETE' }); await loadDetails() }
  catch (failure) { if (failure !== 'cancel' && failure !== 'close') ElMessage.error(errorMessage(failure)) }
}
async function openEditor(assignment?: Assignment, mode: 'edit' | 'correct' | 'copy' = 'edit') {
  copying.value = mode === 'copy'; correction.value = mode === 'correct'
  original.value = assignment
  editingId.value = copying.value ? '' : assignment?.id || ''
  published.value = !copying.value && !!assignment?.published_at
  editorError.value = ''; editorTab.value = correction.value ? 'template' : 'basics'
  note.value = ''
  target.value = selectedClass.value?.archived_at ? classes.value.find(c => !c.archived_at)?.id || '' : selectedId.value
  Object.assign(form, { title: assignment?.title || '', description: assignment?.description || '', deadline: chinaDateInput(assignment?.deadline), allow_late: assignment?.allow_late ?? true, source_root: assignment?.template_json.source_root || 'src', main_class: assignment?.template_json.main_class || 'Main', nodes: assignment ? assignment.template_json.nodes.map(node => ({ ...node })) : [{ path: 'src', kind: 'directory' }, { path: 'src/Main.java', kind: 'file', content: defaultSource }], tests: assignment ? assignment.tests_json.map(test => ({ ...test })) : [] })
  if (copying.value) { form.title = form.title.slice(0, 155) + '（副本）'; form.deadline = '' }
  baseline.value = serializeEditor()
  localKey.value = ['assignment', teacherId, selectedId.value, assignment?.id || 'new', mode].join(':')
  let prior
  try { prior = JSON.parse(sessionStorage.getItem(localKey.value) || 'null') } catch { /* optional cache */ }
  if (prior) {
    try {
      await ElMessageBox.confirm('发现本标签页尚未保存的修改。', '恢复暂存', { confirmButtonText: '恢复编辑', cancelButtonText: '丢弃暂存', distinguishCancelAndClose: true })
      const cached = JSON.parse(prior.data)
      Object.assign(form, cached.form); note.value = cached.note; target.value = cached.target
      if (assignment && prior.revision !== assignment.revision) {
        original.value = { ...assignment, revision: prior.revision }
        editorError.value = '服务器已有更新，请复制保留暂存内容后重新打开，不能直接覆盖。'
      }
    } catch (e) { if (e === 'cancel') forgetDraft(); else return }
  }
  selectedNode.value = Math.max(0, form.nodes.findIndex(n => n.kind === 'file')); editorOpen.value = true
}
function addNode(kind: 'directory' | 'file') { form.nodes.push({ path: kind === 'file' ? `src/NewClass${form.nodes.length}.java` : `src/package${form.nodes.length}`, kind, ...(kind === 'file' ? { content: '' } : {}) }); selectedNode.value = form.nodes.length - 1 }
async function deleteNode(index: number) {
  const node = form.nodes[index]; if (!node) return
  const descendants = node.kind === 'directory' ? form.nodes.filter(item => item.path.startsWith(`${node.path}/`)) : []
  if (descendants.length) {
    try { await ElMessageBox.confirm(`删除“${node.path}”及其中 ${descendants.length} 个文件或子目录？`, '删除模板目录', { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' }) } catch { return }
  }
  form.nodes = form.nodes.filter(item => item !== node && !descendants.includes(item))
  selectedNode.value = Math.max(0, Math.min(selectedNode.value, form.nodes.length - 1))
}
function addTest() { form.tests.push({ id: crypto.randomUUID(), name: `测试 ${form.tests.length + 1}`, stdin: '', expected_output: '', hidden: false }) }
function template(): ProjectTemplate {
  const nodes = new Map<string, TemplateNode>()
  for (const node of form.nodes) {
    const path = node.path.trim()
    if (!path || path.startsWith('/') || path.includes('\\') || path.split('/').some(part => !part || part === '.' || part === '..')) throw new Error('模板路径必须为项目内的相对路径，且不能包含空段或 ..。')
    if (nodes.has(path)) throw new Error(`模板路径重复：${path}`)
    nodes.set(path, { path, kind: node.kind, ...(node.kind === 'file' ? { content: node.content || '' } : {}) })
  }
  for (const path of [...nodes.keys()]) { const parts = path.split('/'); for (let i = 1; i < parts.length; i++) { const parent = parts.slice(0, i).join('/'); if (nodes.get(parent)?.kind === 'file') throw new Error(`文件不能作为父目录：${parent}`); if (!nodes.has(parent)) nodes.set(parent, { path: parent, kind: 'directory' }) } }
  return { source_root: form.source_root.trim(), main_class: form.main_class.trim(), nodes: [...nodes.values()] }
}
const groups = ['当前', '草稿', '已归档', '回收站']
const group = ref('当前')
function bucket(a: Assignment) {
  return a.deleted_at ? '回收站' : a.archived_at ? '已归档' : a.published_at ? '当前' : '草稿'
}
const visible = computed(() => assignments.value.filter(a => bucket(a) === group.value))
const original = ref<Assignment>()
const correction = ref(false)
const copying = ref(false)
const note = ref('')
const target = ref('')
const baseline = ref('')
const localKey = ref('')
const teacherId = session.user?.id
const preview = computed(() => {
  try { return correction.value && original.value ? changes(original.value.template_json, template()) : [] }
  catch { return [] }
})
const dirty = computed(() => editorOpen.value && baseline.value !== serializeEditor())
function serializeEditor() { return JSON.stringify({ form, target: target.value, note: note.value }) }
function beforeUnload(event: BeforeUnloadEvent) {
  if (dirty.value) { event.preventDefault(); event.returnValue = '' }
}
function forgetDraft() {
  try { sessionStorage.removeItem(localKey.value) } catch { /* Storage may be disabled. */ }
}
function remember() {
  if (!localKey.value || !editorOpen.value || session.user?.id !== teacherId) return
  if (!dirty.value) return forgetDraft()
  try { sessionStorage.setItem(localKey.value, JSON.stringify({ data: serializeEditor(), revision: original.value?.revision })) }
  catch { editorError.value = '浏览器暂存空间不足，请在离开页面前先保存。' }
}
watch(dirty, remember)
watch([form, note, target], remember)
async function canLeave() {
  if (saving.value) return false
  if (!dirty.value || !session.user) return true
  try {
    await ElMessageBox.confirm('编辑还没有保存到服务器，确定丢弃这些修改？', '未保存的修改', { confirmButtonText: '丢弃修改', cancelButtonText: '继续编辑', type: 'warning' })
    forgetDraft()
    return true
  } catch { return false }
}
async function closeEditor() { if (await canLeave()) editorOpen.value = false }
onBeforeRouteLeave(canLeave)
onBeforeUnmount(() => {
  window.removeEventListener('beforeunload', beforeUnload)
})

async function lifecycle(a: Assignment, action: 'trash' | 'restore' | 'withdraw' | 'archive' | 'reopen') {
  const config = {
    trash: ['移入回收站', `已有 ${a.claimed} 人领取，${a.submitted} 人提交。删除后停止作答，保留学生代码、提交和反馈，可以恢复。`, '回收站'],
    restore: ['恢复作业', a.published_at ? '先恢复到已归档，学生暂时不能继续作答。' : '恢复为未发布的草稿。', a.published_at ? '已归档' : '草稿'],
    withdraw: ['撤回为草稿', '学生将无法领取。已保存的教师作答会保留。', '草稿'],
    archive: ['归档作业', '停止新的作答，仍可查看记录和批改。', '已归档'],
    reopen: ['恢复作答', a.published_at ? '学生可按原截止规则继续作答。' : '还原到草稿。', a.published_at ? '当前' : '草稿'],
  }[action]
  try {
    await ElMessageBox.confirm(config[1], config[0] + ' · ' + a.title, { confirmButtonText: config[0], cancelButtonText: '取消', type: 'warning' })
    const url = `/assignments/${a.id}`
    if (action === 'archive' || action === 'reopen') await api(url, {
      method: 'PATCH', body: { archived: action === 'archive', expected_revision: a.revision },
    })
    else await api(url + (action === 'trash' ? '' : '/' + action) + '?expected_revision=' + a.revision, {
      method: action === 'trash' ? 'DELETE' : 'POST',
    })
    group.value = config[2]
    await loadDetails()
    ElMessage.success(config[0] + '成功')
  } catch (e) {
    if (e !== 'cancel' && e !== 'close') { ElMessage.error(errorMessage(e)); await loadDetails() }
  }
}

function imported(snapshot: ProjectTemplate) {
  form.nodes = snapshot.nodes; form.source_root = snapshot.source_root; form.main_class = snapshot.main_class
  selectedNode.value = Math.max(0, form.nodes.findIndex(n => n.kind === 'file'))
}
async function saveAssignment(publishNow = false) {
  if (saving.value) return
  editorError.value = ''
  if (!form.title.trim()) { editorError.value = '请输入作业标题。'; editorTab.value = 'basics'; return }
  saving.value = true
  try {
    const tree = template()
    const url = '/assignments/' + editingId.value
    const revision = original.value?.revision
    if (correction.value || publishNow) {
      if (correction.value && (!preview.value.length || !note.value.trim())) throw new Error('请修改文件并填写更正说明。')
      const list = correction.value ? preview.value : tree.nodes.map(n => n.path)
      const message = correction.value
        ? '已有副本不会被覆盖。学生将收到以下说明。\n' + note.value.trim()
        : '请检查将发给学生的文件，避免包含答案。未通过编译的填空模板也可以发布。发布后更换测试需复制新草稿。'
      await ElMessageBox.confirm(message + '\n\n' + list.join('\n'), correction.value ? '发布模板更正' : '发布作业',
        { confirmButtonText: correction.value ? '确认更正' : '确认发布', cancelButtonText: '继续编辑', type: 'warning', customClass: 'assignment-preview' })
    }
    if (correction.value) {
      await api(url + '/corrections', { method: 'POST', body: { template_json: tree, note: note.value, expected_revision: revision } })
    } else {
      const body: Record<string, unknown> = {
        title: form.title.trim(), description: form.description,
        deadline: form.deadline ? `${form.deadline}:00+08:00` : null, allow_late: form.allow_late,
      }
      if (editingId.value) {
        body.expected_revision = revision
        if (form.deadline === chinaDateInput(original.value?.deadline)) delete body.deadline
      }
      if (!published.value) { body.template_json = tree; body.tests_json = form.tests }
      const saved = await api<Assignment>(editingId.value ? url : `/classes/${target.value}/assignments`, {
        method: editingId.value ? 'PATCH' : 'POST', body,
      })
      editingId.value = saved.id; original.value = saved
      if (publishNow) await api(`/assignments/${saved.id}/publish?expected_revision=${saved.revision}`, { method: 'POST' })
    }
    forgetDraft(); editorOpen.value = false
    selectedId.value = target.value
    group.value = publishNow || correction.value ? '当前' : original.value ? bucket(original.value) : '草稿'
    await loadDetails(); ElMessage.success(correction.value ? '模板更正已发布' : publishNow ? '作业已发布' : '作业已保存')
  } catch (failure) {
    if (failure !== 'cancel' && failure !== 'close') editorError.value = errorMessage(failure)
  } finally { saving.value = false }
}
onMounted(() => {
  window.addEventListener('beforeunload', beforeUnload)
  void load()
})
</script>

<template>
  <div class="page-container">
    <div class="page-heading"><div><span class="eyebrow">教师工作台</span><h1>把课堂的每一步，看清楚。</h1><p>管理班级与作业，关注学生的真实尝试和求助。</p></div><el-button type="primary" @click="className = ''; classError = ''; classDialog = true">＋ 新建班级</el-button></div>
    <el-alert v-if="error" :title="error" type="error" :closable="false" class="mb-16"><el-button link @click="load">重试</el-button></el-alert>
    <PersonalPractices />
    <div class="teacher-layout"><aside class="class-sidebar panel"><div class="sidebar-heading">我的班级 <span>{{ classes.length }}</span></div><el-skeleton v-if="loading && !classes.length" :rows="3" animated /><button v-for="classroom in classes" :key="classroom.id" class="class-item" :class="{ active: selectedId === classroom.id }" @click="selectedId = classroom.id; practiceStudentId = ''; loadDetails()"><span class="class-icon">▦</span><span>{{ classroom.name }}<small>{{ classroom.archived_at ? '已归档' : '教学中' }}</small></span><span class="class-chevron">›</span></button><p v-if="!loading && !classes.length" class="muted sidebar-empty">从创建第一个班级开始。</p></aside>
      <section class="class-content" v-if="selectedClass"><div class="panel class-heading"><div><h2>{{ selectedClass.name }} <el-tag v-if="selectedClass.archived_at" type="info">已归档</el-tag></h2><p class="muted">{{ students.length }} 位学生 · {{ assignments.length }} 份作业</p></div><div class="toolbar"><el-button @click="renameClass">重命名</el-button><el-button @click="archiveClass">{{ selectedClass.archived_at ? '恢复班级' : '归档' }}</el-button></div></div><el-alert v-if="selectedClass.archived_at" title="班级已归档，历史记录保留，停止新的作答。" type="info" :closable="false" class="mb-16" />
        <div class="panel class-tabs" v-loading="detailLoading"><el-tabs v-model="activeTab"><el-tab-pane label="作业" name="assignments">
          <div class="section-heading">
            <el-radio-group v-model="group" aria-label="作业状态">
              <el-radio-button v-for="g in groups" :key="g" :value="g">{{ g }} · {{ assignments.filter(a => bucket(a) === g).length }}</el-radio-button>
            </el-radio-group>
            <div class="toolbar"><el-button @click="loadDetails">刷新</el-button>
              <el-button type="primary" :disabled="!!selectedClass.archived_at" @click="openEditor()">＋ 新建作业</el-button>
            </div>
          </div>
          <p v-if="group === '回收站'" class="muted">保留学生代码、成绩和提交。已发布作业恢复后先进入归档。</p>
          <div v-if="visible.length" class="teacher-assignment-list">
            <article v-for="a in visible" :key="a.id" class="teacher-assignment-row" style="flex-wrap:wrap">
              <div class="grow" style="min-width:245px">
                <div class="row-title"><h3>{{ a.title }}</h3><el-tag size="small">模板 v{{ a.template_version }}</el-tag></div>
                <p>已领取 {{ a.claimed }} · 已提交 {{ a.submitted }} · 待批改 {{ a.pending }}</p>
                <p class="muted">截止 {{ formatDate(a.deadline) }} · {{ a.tests_json.length }} 个测试 · {{ a.allow_late ? '允许补交' : '不接受补交' }}</p>
                <p class="muted" v-if="a.updated_at">更新 {{ formatDate(a.updated_at) }}</p>
                <p v-if="a.demonstration != null" class="muted">教师作答来自{{ a.demonstration ? '模板 v' + a.demonstration : '旧副本' }}，不会自动更新</p>
              </div>
              <div class="toolbar">
                <el-button v-if="a.deleted_at" :disabled="!!selectedClass.archived_at" type="primary" @click="lifecycle(a, 'restore')">恢复作业</el-button>
                <template v-else>
                  <el-button :disabled="!!selectedClass.archived_at" @click="openEditor(a)">{{ a.published_at ? '作业设置' : '编辑与发布' }}</el-button>
                  <el-button v-if="group === '当前'" :disabled="!!selectedClass.archived_at" @click="openEditor(a, 'correct')">更正模板</el-button>
                  <el-button v-if="a.archived_at" :disabled="!!selectedClass.archived_at" @click="lifecycle(a, 'reopen')">{{ a.published_at ? '恢复作答' : '恢复草稿' }}</el-button>
                </template>
                <el-button v-if="a.published_at" type="primary" plain @click="router.push(`/teacher/assignments/${a.id}`)">{{ a.deleted_at ? '查看进度' : '进度与批改 →' }}</el-button>
                <el-dropdown v-if="!a.deleted_at" trigger="click">
                  <el-button>更多 ▾</el-button>
                  <template #dropdown>
                    <el-dropdown-menu>
                      <el-dropdown-item :disabled="!!pendingAssignment || !!a.archived_at || !!selectedClass.archived_at" @click="tryAssignment(a)">{{ a.demonstration != null ? '继续教师作答' : '教师作答' }}</el-dropdown-item>
                      <el-dropdown-item :disabled="!classes.some(c => !c.archived_at)" @click="openEditor(a, 'copy')">复制为新草稿</el-dropdown-item>
                      <el-dropdown-item v-if="a.published_at" :disabled="!!a.claimed || !!selectedClass.archived_at" @click="lifecycle(a, 'withdraw')">{{ a.claimed ? '已有领取，无法撤回' : '撤回为草稿' }}</el-dropdown-item>
                      <el-dropdown-item v-if="group === '当前'" :disabled="!!selectedClass.archived_at" @click="lifecycle(a, 'archive')">归档作业</el-dropdown-item>
                      <el-dropdown-item divided :disabled="!!selectedClass.archived_at" @click="lifecycle(a, 'trash')"><span style="color:var(--el-color-danger)">删除作业</span></el-dropdown-item>
                    </el-dropdown-menu>
                  </template>
                </el-dropdown>
              </div>
            </article>
          </div>
          <el-empty v-else :description="'暂无' + group + '作业'" :image-size="80" />
</el-tab-pane>
        <el-tab-pane label="课堂资料" name="materials"><ClassMaterials v-if="activeTab === 'materials'" :key="selectedId" :classroom="selectedClass" /></el-tab-pane><el-tab-pane label="学生名单" name="students"><div class="section-heading"><h3>学生名单</h3><el-button type="primary" :disabled="!!selectedClass.archived_at" @click="openStudent">＋ 添加学生</el-button></div><el-table :data="students" empty-text="还没有学生，添加已有账号或创建新账号。"><el-table-column prop="name" label="姓名" /><el-table-column prop="username" label="账号" /><el-table-column label="账号状态"><template #default="{ row }"><el-tag :type="row.must_change_password ? 'warning' : 'success'" size="small">{{ row.must_change_password ? '待修改密码' : '正常' }}</el-tag></template></el-table-column><el-table-column label="操作" width="320"><template #default="{ row }"><el-button type="primary" link @click="practiceStudentId = row.id; activeTab = 'practices'">查看练习与草稿</el-button><StudentPasswordReset :class-id="selectedId" :student="row" @reset="row.must_change_password = true" /><el-button text type="danger" @click="removeStudent(row)">移出班级</el-button></template></el-table-column></el-table><p class="muted table-note">移出学生会撤销本班作业访问；不再任教该学生时，教师也不能查看其个人练习。忘记密码时可重置为一次性临时密码；请核对学生账号后操作。</p></el-tab-pane><el-tab-pane label="练习与草稿" name="practices"><TeacherPractices v-if="activeTab === 'practices'" :key="selectedId" :class-id="selectedId" :students="students" :initial-student-id="practiceStudentId" /></el-tab-pane></el-tabs></div>
      </section><section v-else-if="!loading" class="panel empty-class"><el-empty description="先新建一个班级，再添加学生和发布作业。" /></section>
    </div>
    <el-dialog v-model="classDialog" title="新建班级" width="420px"><el-alert v-if="classError" :title="classError" type="error" :closable="false" class="mb-16" /><el-form label-position="top"><el-form-item label="班级名称"><el-input v-model="className" maxlength="100" placeholder="例如：2026 级 Java 入门一班" @keyup.enter="createClass" /></el-form-item></el-form><template #footer><el-button @click="classDialog = false">取消</el-button><el-button type="primary" :loading="classSaving" @click="createClass">创建班级</el-button></template></el-dialog>
    <el-dialog v-model="studentDialog" title="添加学生" width="460px"><el-radio-group v-model="studentMode" class="mb-16"><el-radio-button value="new">创建新账号</el-radio-button><el-radio-button value="existing">加入已有账号</el-radio-button></el-radio-group><el-alert v-if="studentError" :title="studentError" type="error" :closable="false" class="mb-16" /><el-form label-position="top"><el-form-item label="学号 / 原账号"><el-input v-model="studentForm.username" autocomplete="off" placeholder="例如：s2026001" maxlength="100" /></el-form-item><template v-if="studentMode === 'new'"><el-form-item label="姓名 / 英文名"><el-input v-model="studentForm.name" maxlength="100" /></el-form-item><el-form-item label="一次性初始密码"><el-input v-model="studentForm.password" type="password" show-password autocomplete="new-password" :placeholder="PASSWORD_LENGTH_MESSAGE" /></el-form-item><p class="muted">学号 / 账号作为固定登录入口。英文名需 2–80 个字符，以英文字母开头，其余可用英文字母、数字、.、_、-，不含空格；唯一时可用于登录，重名时使用学号。请将初始密码告知学生，首次登录必须修改。账号已存在时，请切换到“加入已有账号”。</p></template><p class="muted" v-else>请按学号或原账号加入班级，学生继续使用已有密码；英文名可用于登录，此处仍需填写准确账号。</p></el-form><template #footer><el-button @click="studentDialog = false">取消</el-button><el-button type="primary" :loading="studentSaving" @click="addStudent">添加到班级</el-button></template></el-dialog>
    <el-drawer v-model="editorOpen" :before-close="closeEditor" destroy-on-close :title="correction ? '更正模板' : copying ? '复制为新草稿' : editingId ? (published ? '作业设置 · 已发布' : '编辑作业草稿') : '新建作业'" size="min(900px, 95vw)" :close-on-click-modal="false"><el-alert v-if="editorError" :title="editorError" type="error" :closable="false" class="mb-16" /><el-alert v-if="correction" title="只更新模板文件。保留学生已有代码、提交和成绩。修改启动类、源码目录或测试请复制为新草稿。" type="info" :closable="false" />
      <el-alert v-else-if="published" title="可修改标题、说明、截止和补交设置。修改模板请从列表选择更正模板。" type="info" :closable="false" />
      <fieldset :disabled="saving" style="border:0;padding:0;min-width:0"><el-tabs v-model="editorTab">
      <el-tab-pane v-if="!correction" label="作业要求" name="basics"><el-form label-position="top">
      <el-form-item v-if="copying" label="目标班级"><el-select v-model="target"><el-option v-for="c in classes.filter(c => !c.archived_at)" :key="c.id" :label="c.name" :value="c.id" /></el-select></el-form-item>
      <el-form-item label="作业标题" required><el-input v-model="form.title" maxlength="160" /></el-form-item><el-form-item label="要求与说明"><el-input v-model="form.description" type="textarea" :rows="9" placeholder="说明学习目标、输入输出要求与注意事项…" /></el-form-item><div class="two-columns"><el-form-item label="截止时间（北京时间，可留空）"><input v-model="form.deadline" type="datetime-local" class="native-input" /></el-form-item><el-form-item label="截止后的提交"><el-switch v-model="form.allow_late" active-text="允许补交，记录迟交" inactive-text="不接受补交" /></el-form-item></div></el-form></el-tab-pane>
      <el-tab-pane label="项目模板" name="template"><div v-if="correction">
        <el-input v-model="note" placeholder="更正说明（必填，将展示给学生）" maxlength="1000" show-word-limit />
        <p class="muted" style="max-height:90px; overflow:auto">{{ preview.join(' · ') || '尚无文件变化' }}</p>
      </div>
      <TemplateTrial :class-id="target" :template="template" :tests="form.tests" :allow-import="!published" @imported="imported" />
      <p class="muted">模板分别复制给每位学生；使用相对路径，父目录自动创建。仅支持 UTF-8 文本文件。</p><el-form label-position="top" :disabled="published && !correction"><div class="two-columns"><el-form-item label="源码目录"><el-input v-model="form.source_root" :disabled="published" placeholder="src" /></el-form-item><el-form-item label="完整主类名"><el-input v-model="form.main_class" :disabled="published" placeholder="demo.Main" /></el-form-item></div><div class="template-editor"><div class="template-files"><div v-for="(node, index) in form.nodes" :key="index" class="template-file-row" :class="{ selected: selectedNode === index }" @click="selectedNode = index"><span>{{ node.kind === 'directory' ? '▸' : '◇' }}</span><el-input v-model="node.path" size="small" aria-label="模板文件路径" /><el-button text type="danger" :disabled="published && !correction" @click.stop="deleteNode(index)" aria-label="删除模板节点">×</el-button></div><div class="toolbar template-add"><el-button size="small" :disabled="published && !correction" @click="addNode('file')">＋ 文件</el-button><el-button size="small" :disabled="published && !correction" @click="addNode('directory')">＋ 目录</el-button></div></div><div class="template-source"><template v-if="activeNode?.kind === 'file'"><div class="source-title">{{ activeNode.path }}</div><el-input v-model="activeNode.content" type="textarea" :rows="17" spellcheck="false" aria-label="模板文件内容" /></template><el-empty v-else description="选择文件编辑初始内容" :image-size="60" /></div></div></el-form></el-tab-pane>
      <el-tab-pane :label="`测试用例 (${form.tests.length}/10)`" name="tests"><p class="muted">逐例独立执行。只忽略末尾换行差异，其余字符精确比较。隐藏用例的输入、期望和日志仅教师可见。</p><div v-for="(test, index) in form.tests" :key="test.id" class="test-editor"><div class="section-heading"><el-input v-model="test.name" :disabled="published" aria-label="用例名称" style="max-width: 280px" /><div class="toolbar"><el-switch v-model="test.hidden" :disabled="published" active-text="隐藏测试" inactive-text="公开样例" /><el-button text type="danger" :disabled="published" @click="form.tests.splice(index, 1)">删除</el-button></div></div><div class="two-columns"><el-form-item label="标准输入"><el-input v-model="test.stdin" type="textarea" :rows="4" :disabled="published" /></el-form-item><el-form-item label="期望输出"><el-input v-model="test.expected_output" type="textarea" :rows="4" :disabled="published" /></el-form-item></div></div><el-empty v-if="!form.tests.length" description="无测试时，提交直接等待教师批改。" :image-size="70" /><el-button v-if="!published" :disabled="form.tests.length >= 10" @click="addTest">＋ 添加测试用例</el-button></el-tab-pane></el-tabs></fieldset><template #footer><div class="drawer-footer"><span class="muted">固定工具链 Java 17</span><div><el-button @click="closeEditor">关闭</el-button><el-button :loading="saving" @click="saveAssignment()">{{ correction ? '发布更正' : published ? '保存设置' : '保存草稿' }}</el-button><el-button v-if="!published && !copying" type="primary" :loading="saving" @click="saveAssignment(true)">保存并发布</el-button></div></div></template></el-drawer>
  </div>
</template>

<style>
.assignment-preview .el-message-box__message { white-space:pre-wrap; max-height:50vh; overflow:auto; overflow-wrap:anywhere }
.teacher-assignment-row .toolbar { flex-wrap:wrap }
</style>
