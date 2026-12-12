<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api, apiList, errorMessage, formatDate } from '../api/client'
import type { Classroom, Material, MaterialFile, MaterialSummary, Project } from '../api/types'
import { session } from '../session'

const props = withDefaults(defineProps<{ classroom: Classroom; allowPractice?: boolean }>(), { allowPractice: true })
const emit = defineEmits<{ read: [] }>()
const router = useRouter()
const teacher = computed(() => session.user?.role === 'teacher')
const labels = { tip: '课堂 Tips', note: '课堂笔记', code: '案例代码' }
const rows = ref<MaterialSummary[]>([])
const kind = ref('all'); const query = ref(''); const loading = ref(false); const error = ref('')
const selected = ref<Material | null>(null); const opening = ref(''); const fileIndex = ref(0)
const acting = ref(false); const editorOpen = ref(false); const editorError = ref('')
const editingId = ref(''); const expectedRevision = ref(1); const editingPublished = ref(false)
const form = reactive({ kind: 'tip' as Material['kind'], title: '', body: '', pinned: false, source_root: 'src', main_class: 'Main', files: [] as MaterialFile[] })
const editFile = ref(0); const importBusy = ref(false); const importInput = ref<HTMLInputElement>()
const draftKey = computed(() => `classroom-material-draft:${session.user?.id}:${props.classroom.id}`)
const hasDraft = ref(false); const draftError = ref('')
let initialForm = ''; let listRequest = 0; let detailRequest = 0; let timer: ReturnType<typeof setInterval> | undefined
const latest = computed(() => rows.value.find(item => item.id === selected.value?.id))
const outdated = computed(() => !!selected.value && latest.value?.revision !== selected.value.revision)
const currentFile = computed(() => selected.value?.files[fileIndex.value])
const canEdit = computed(() => teacher.value && !props.classroom.archived_at)
const dirty = computed(() => JSON.stringify(form) !== initialForm)

async function load(quiet = false) {
  const request = ++listRequest
  if (!quiet) { loading.value = true; error.value = '' }
  try {
    const items = await apiList<MaterialSummary>(`/classes/${props.classroom.id}/materials?kind=${kind.value}&q=${encodeURIComponent(query.value.trim())}`)
    if (request !== listRequest) return
    rows.value = items
    if (selected.value && !items.some(item => item.id === selected.value?.id)) {
      selected.value = null
      if (!teacher.value) ElMessage.info('资料已撤回或访问权限已变化。')
    }
    error.value = ''
  } catch (failure) {
    if (request === listRequest) {
      error.value = errorMessage(failure)
      if (!teacher.value && failure instanceof Error && 'status' in failure && [403, 404].includes(Number(failure.status))) { rows.value = []; selected.value = null }
    }
  } finally { if (request === listRequest) loading.value = false }
}
function filterMaterials() { detailRequest++; selected.value = null; void load() }
function initialFile(item: Material) {
  const main = `${item.source_root === '.' ? '' : item.source_root + '/'}${item.main_class.replace(/\./g, '/')}.java`
  return Math.max(0, item.files.findIndex(file => file.path === main))
}
async function openMaterial(id: string) {
  const request = ++detailRequest; opening.value = id; error.value = ''
  try {
    const item = await api<Material>(`/materials/${id}`)
    if (request !== detailRequest) return
    selected.value = item; fileIndex.value = initialFile(item)
    if (!teacher.value) {
      await api<void>(`/materials/${id}/read`, { method: 'POST', body: { expected_revision: item.revision } })
      if (request !== detailRequest) return
      item.unread = false
      const row = rows.value.find(row => row.id === id); if (row) row.unread = false
      emit('read')
    }
  } catch (failure) { if (request === detailRequest) { error.value = errorMessage(failure); if (failure instanceof Error && 'status' in failure && [403, 404].includes(Number(failure.status))) selected.value = null } }
  finally { if (request === detailRequest) opening.value = '' }
}
async function confirmReplaceDraft() {
  if (!hasDraft.value) return true
  try { await ElMessageBox.confirm('新的编辑会替换当前浏览器的未提交暂存。需要保留时，请先恢复编辑并保存草稿。', '开始新的编辑', { confirmButtonText: '替换暂存并继续', cancelButtonText: '保留暂存' }); return true } catch { return false }
}
async function newMaterial() {
  if (!await confirmReplaceDraft()) return
  editingId.value = ''; expectedRevision.value = 1; editingPublished.value = false; editorError.value = ''
  Object.assign(form, { kind: 'tip', title: '', body: '', pinned: false, source_root: 'src', main_class: 'Main', files: [] })
  editFile.value = 0; initialForm = JSON.stringify(form); editorOpen.value = true
}
async function editMaterial() {
  if (!await confirmReplaceDraft()) return
  const item = selected.value; if (!item) return
  editingId.value = item.id; expectedRevision.value = item.revision; editingPublished.value = !!item.published_at; editorError.value = ''
  Object.assign(form, { kind: item.kind, title: item.title, body: item.body, pinned: item.pinned, source_root: item.source_root, main_class: item.main_class, files: item.files.map(file => ({ ...file })) })
  editFile.value = 0; initialForm = JSON.stringify(form); editorOpen.value = true
}
function rememberDraft() {
  if (!editorOpen.value || !teacher.value) return
  try {
    sessionStorage.setItem(draftKey.value, JSON.stringify({ editingId: editingId.value, revision: expectedRevision.value, published: editingPublished.value, form }))
    hasDraft.value = true; draftError.value = ''
  } catch { draftError.value = '浏览器暂存失败，请先保存草稿再离开页面。' }
}
watch(form, rememberDraft, { deep: true })
function restoreDraft() {
  try {
    const saved = JSON.parse(sessionStorage.getItem(draftKey.value) || 'null')
    if (!saved?.form) return
    editingId.value = saved.editingId; expectedRevision.value = saved.revision; editingPublished.value = saved.published
    Object.assign(form, saved.form); editorError.value = ''; initialForm = ''; editFile.value = 0
    editorOpen.value = true
  } catch { ElMessage.error('暂存内容无法读取，请重新编辑。') }
}
async function discardDraft() {
  try { await ElMessageBox.confirm('丢弃浏览器暂存的编辑？服务器上已保存的资料不受影响。', '丢弃暂存', { confirmButtonText: '丢弃', cancelButtonText: '保留' }); sessionStorage.removeItem(draftKey.value); hasDraft.value = false } catch { /* Keep draft. */ }
}
async function closeEditor(done: () => void) {
  if (dirty.value) {
    try { await ElMessageBox.confirm('未提交的编辑已暂存在当前浏览器，稍后可恢复。确认关闭编辑？', '关闭编辑', { confirmButtonText: '关闭并保留暂存', cancelButtonText: '继续编辑' }) } catch { return }
  }
  done()
}
async function save(status: 'draft' | 'published') {
  if (!form.title.trim()) { editorError.value = '请填写资料标题。'; return }
  acting.value = true; editorError.value = ''
  try {
    const body = { ...form, status, ...(editingId.value ? { expected_revision: expectedRevision.value } : {}) }
    const item = await api<Material>(editingId.value ? `/materials/${editingId.value}` : `/classes/${props.classroom.id}/materials`, { method: editingId.value ? 'PUT' : 'POST', body })
    initialForm = JSON.stringify(form); editorOpen.value = false; hasDraft.value = false
    sessionStorage.removeItem(draftKey.value); selected.value = item; fileIndex.value = initialFile(item)
    kind.value = 'all'; query.value = ''; await load(); ElMessage.success(status === 'published' ? '已发送到班级，学生可以查看。' : '草稿已保存，学生暂不可见。')
  } catch (failure) { editorError.value = errorMessage(failure) }
  finally { acting.value = false }
}
async function withdraw() {
  const item = selected.value; if (!item) return
  try {
    await ElMessageBox.confirm('撤回后学生无法继续查看或下载资料，已有的个人练习副本会保留。', '撤回资料', { confirmButtonText: '撤回为草稿', cancelButtonText: '取消' })
    acting.value = true
    selected.value = await api<Material>(`/materials/${item.id}`, { method: 'PUT', body: { kind: item.kind, title: item.title, body: item.body, files: item.files, source_root: item.source_root, main_class: item.main_class, pinned: item.pinned, expected_revision: item.revision, status: 'draft' } })
    await load(); ElMessage.success('已撤回为草稿，可编辑后重新发布。')
  } catch (failure) { if (failure !== 'cancel' && failure !== 'close') ElMessage.error(errorMessage(failure)) }
  finally { acting.value = false }
}
function addFile() {
  let n = form.files.length + 1
  while (form.files.some(file => file.path === `src/Example${n}.java`)) n++
  form.files.push({ path: `src/Example${n}.java`, content: '' }); editFile.value = form.files.length - 1
}
function addJavaExample() {
  if (form.files.length) return
  form.source_root = 'src'; form.main_class = 'Main'
  form.files.push({ path: 'src/Main.java', content: 'public class Main {\n    public static void main(String[] args) {\n        System.out.println("Hello, classroom!");\n    }\n}\n' })
}
watch(() => form.kind, value => { if (value === 'code' && editorOpen.value && !form.files.length) addJavaExample() })
async function importFiles(event: Event) {
  const input = event.target as HTMLInputElement; const files = [...(input.files || [])]; importBusy.value = true; editorError.value = ''
  try {
    if (form.files.length + files.length > 50) throw new Error('每份资料最多 50 个文件。')
    const pending: MaterialFile[] = []
    for (const file of files) {
      if (file.size > 256 * 1024) throw new Error(`${file.name} 超过 256 KiB。`)
      const content = new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer())
      if (content.includes('\u0000')) throw new Error('只支持 UTF-8 文本文件。')
      const path = file.name.endsWith('.java') ? `${form.source_root === '.' ? '' : form.source_root + '/'}${file.name}` : file.name
      if ([...form.files, ...pending].some(item => item.path === path)) throw new Error(`${path} 已存在，请先移除或重命名已有文件。`)
      pending.push({ path, content })
    }
    form.files.push(...pending); editFile.value = Math.max(0, form.files.length - 1)
  } catch (failure) { editorError.value = errorMessage(failure) }
  finally { importBusy.value = false; input.value = '' }
}
async function copy(text: string) {
  try { await navigator.clipboard.writeText(text); ElMessage.success('已复制。') }
  catch { ElMessage.info('浏览器未允许复制，请选中文本手动复制。') }
}
async function download() {
  const item = selected.value; if (!item) return
  acting.value = true
  try {
    const response = await fetch(`/api/materials/${item.id}/download`, { credentials: 'same-origin' })
    if (!response.ok) { const error = await response.json().catch(() => ({})); throw new Error(error.detail || '下载失败，请刷新资料后重试。') }
    const url = URL.createObjectURL(await response.blob()); const link = document.createElement('a')
    link.href = url; link.download = `${item.title.replace(/[\\/:*?"<>|]/g, '_')}.zip`; link.click(); setTimeout(() => URL.revokeObjectURL(url), 1000)
  } catch (failure) { ElMessage.error(errorMessage(failure)) }
  finally { acting.value = false }
}
async function practice() {
  const item = selected.value; if (!item) return
  acting.value = true
  try { const project = await api<Project>(`/materials/${item.id}/practice`, { method: 'POST', body: { expected_revision: item.revision } }); await router.push(`/projects/${project.id}`) }
  catch (failure) { ElMessage.error(errorMessage(failure)) }
  finally { acting.value = false }
}
function explicitLogout() { editorOpen.value = false; hasDraft.value = false }
function focusRefresh() { if (!document.hidden) void load(true) }
onMounted(() => {
  void load(); timer = setInterval(focusRefresh, 15000); window.addEventListener('focus', focusRefresh); window.addEventListener('classroom:explicit-logout', explicitLogout)
  try { hasDraft.value = !!sessionStorage.getItem(draftKey.value) } catch { /* Server drafts remain available. */ }
})
onBeforeUnmount(() => { rememberDraft(); listRequest++; detailRequest++; clearInterval(timer); window.removeEventListener('focus', focusRefresh); window.removeEventListener('classroom:explicit-logout', explicitLogout) })
</script>

<template>
  <section class="materials" aria-label="课堂资料">
    <div class="section-heading"><div><h2>课堂资料</h2><p class="muted material-caption">{{ teacher ? '把一个提示、一页笔记或一组案例代码，发送给全班。' : '老师分享的 Tips、笔记与代码案例；打开资料后会标记为已查看。' }}</p></div><el-button v-if="canEdit" type="primary" @click="newMaterial">＋ 发布资料</el-button></div>
    <el-alert v-if="error" :title="error" type="error" :closable="false" class="mb-16" />
    <el-alert v-if="hasDraft && canEdit && !editorOpen" title="此浏览器有未提交的资料编辑。" type="info" :closable="false" class="mb-16"><el-button link @click="restoreDraft">恢复编辑</el-button><el-button link @click="discardDraft">丢弃暂存</el-button></el-alert>
    <div class="material-filters"><el-radio-group v-model="kind" @change="filterMaterials"><el-radio-button value="all">全部</el-radio-button><el-radio-button value="tip">Tips</el-radio-button><el-radio-button value="note">笔记</el-radio-button><el-radio-button value="code">案例代码</el-radio-button></el-radio-group><el-input v-model="query" placeholder="搜索资料标题" aria-label="搜索资料标题" clearable @keyup.enter="filterMaterials" @clear="filterMaterials" /><el-button :loading="loading" @click="load()">刷新资料</el-button></div>
    <div class="material-layout">
      <aside class="material-list" aria-label="资料列表"><el-skeleton v-if="loading && !rows.length" :rows="5" animated /><el-empty v-else-if="!rows.length" :description="teacher ? '还没有资料。先写一条课堂 Tips 吧。' : '老师发布的资料会出现在这里。'" :image-size="75" />
        <button type="button" v-for="item in rows" :key="item.id" class="material-card" :class="{ selected: selected?.id === item.id }" :aria-pressed="selected?.id === item.id" @click="openMaterial(item.id)"><span class="material-meta"><span>{{ labels[item.kind] }}</span><el-tag v-if="item.pinned" size="small">置顶</el-tag><el-tag v-if="!item.published_at" type="info" size="small">草稿</el-tag><el-tag v-if="item.unread" type="warning" size="small">未读</el-tag></span><strong>{{ item.title }}</strong><p>{{ item.preview || `${item.file_count} 个案例文件` }}</p><small>{{ opening === item.id ? '正在打开…' : `更新 ${formatDate(item.updated_at)}` }}<span v-if="teacher && item.published_at"> · {{ item.read_count }}/{{ item.student_count }} 已查看</span></small></button>
      </aside>
      <article v-if="selected" class="material-detail" aria-label="资料详情"><div class="material-meta"><span>{{ labels[selected.kind] }}</span><el-tag v-if="!selected.published_at" type="info" size="small">草稿 · 学生不可见</el-tag><span>更新 {{ formatDate(selected.updated_at) }}</span></div><h2>{{ selected.title }}</h2>
        <el-alert v-if="outdated" title="资料已有新版本，请刷新后查看。" type="warning" :closable="false" class="mb-16"><el-button link @click="openMaterial(selected.id)">查看最新版本</el-button></el-alert>
        <div class="toolbar material-actions"><el-button v-if="canEdit" :disabled="outdated" @click="editMaterial">编辑资料</el-button><el-button v-if="canEdit && selected.published_at" :loading="acting" :disabled="outdated" @click="withdraw">撤回为草稿</el-button><el-button v-if="selected.body" @click="copy(selected.body)">复制正文</el-button><el-button v-if="selected.files.length" :loading="acting" :disabled="outdated" @click="download">下载全部文件</el-button><el-button v-if="!teacher && allowPractice !== false && selected.kind === 'code'" type="primary" :loading="acting" :disabled="outdated || !!classroom.archived_at" @click="practice">打开我的练习副本 →</el-button></div>
        <p v-if="teacher && selected.published_at" class="muted">{{ latest?.read_count ?? selected.read_count }} / {{ selected.student_count }} 位学生已打开当前版本。更新发布后会再次提示未读。</p>
        <div v-if="selected.body" class="material-body">{{ selected.body }}</div>
        <section v-if="selected.files.length" class="material-code"><div class="section-heading"><h3>案例文件 <span class="count-badge">{{ selected.files.length }}</span></h3><el-button size="small" @click="copy(currentFile?.content || '')">复制当前代码</el-button></div><div class="material-code-grid"><nav aria-label="案例文件"><button type="button" v-for="(file, index) in selected.files" :key="file.path" :class="{ active: fileIndex === index }" @click="fileIndex = index">{{ file.path }}</button></nav><div class="material-code-content"><strong>{{ currentFile?.path }}</strong><pre tabindex="0"><code>{{ currentFile?.content }}</code></pre></div></div><p class="muted" v-if="selected.kind === 'code'">Java 17 · 源码目录 {{ selected.source_root }} · 主类 {{ selected.main_class }}。练习副本由你独立编辑，后续资料更新不会覆盖你的代码。</p></section>
      </article><div v-else class="material-detail material-placeholder"><span class="file-symbol">≡</span><h3>让课堂中的好方法留在这里</h3><p class="muted">选择一份资料，查看正文和案例代码。</p></div>
    </div>
    <el-drawer v-model="editorOpen" :title="editingId ? '编辑课堂资料' : '发布课堂资料'" size="min(900px, 96vw)" :close-on-click-modal="false" :before-close="closeEditor">
      <el-alert v-if="editorError || draftError" :title="editorError || draftError" type="error" :closable="false" class="mb-16" />
      <p class="muted">草稿仅自己可见。发布后，全班学生会收到未读提示。正文按纯文本显示，保留换行与代码字符。</p>
      <el-form label-position="top"><div class="two-columns"><el-form-item label="资料类型"><el-radio-group v-model="form.kind"><el-radio-button value="tip">Tips</el-radio-button><el-radio-button value="note">笔记</el-radio-button><el-radio-button value="code">案例代码</el-radio-button></el-radio-group></el-form-item><el-form-item label="展示位置"><el-checkbox v-model="form.pinned">置顶，方便课堂中随时查看</el-checkbox></el-form-item></div><el-form-item label="资料标题" required><el-input v-model="form.title" aria-label="资料标题" maxlength="160" show-word-limit placeholder="例如：循环边界的三个检查点" /></el-form-item><el-form-item label="正文 / 课堂说明"><el-input v-model="form.body" aria-label="正文 / 课堂说明" type="textarea" :rows="8" maxlength="50000" placeholder="写下 Tips、课堂笔记或案例的使用说明…" /></el-form-item>
      <div class="section-heading"><h3>案例文件（可选）</h3><div class="toolbar"><input ref="importInput" type="file" multiple hidden @change="importFiles" /><el-button :loading="importBusy" :disabled="form.files.length >= 50" @click="importInput?.click()">导入文本文件</el-button><el-button :disabled="form.files.length >= 50" @click="addFile">＋ 添加文件</el-button></div></div><p class="muted">支持 Java、笔记和文本资源。最多 50 个文件，每个 256 KiB，总量 2 MiB；可修改相对路径来组织包和目录。</p>
      <div v-if="form.files.length" class="material-editor-files"><div class="material-file-tabs"><button type="button" v-for="(file, index) in form.files" :key="index" :class="{ active: editFile === index }" @click="editFile = index">{{ file.path || '未命名文件' }}</button></div><template v-if="form.files[editFile]"><el-form-item label="文件相对路径"><div class="material-file-path"><el-input v-model="form.files[editFile]!.path" placeholder="例如：src/demo/Main.java" aria-label="文件相对路径" /><el-button type="danger" plain @click="form.files.splice(editFile, 1); editFile = Math.max(0, editFile - 1)">移除此文件</el-button></div></el-form-item><el-form-item label="文件内容"><el-input v-model="form.files[editFile]!.content" class="material-source-input" type="textarea" :rows="14" aria-label="文件内容" spellcheck="false" /></el-form-item></template></div>
      <div v-if="form.kind === 'code'" class="two-columns"><el-form-item label="源码目录"><el-input v-model="form.source_root" placeholder="src 或 ." /></el-form-item><el-form-item label="Java 启动类"><el-input v-model="form.main_class" placeholder="Main 或 demo.Main" /></el-form-item></div></el-form>
      <template #footer><div class="material-editor-footer"><span class="muted">{{ hasDraft ? '未提交的编辑已暂存于此浏览器' : '保存草稿后可随时继续编辑' }}</span><el-button v-if="!editingPublished" :loading="acting" :disabled="importBusy" @click="save('draft')">保存草稿</el-button><el-button type="primary" :loading="acting" :disabled="importBusy" @click="save('published')">{{ editingPublished ? '更新并发送给全班' : '发布给全班' }}</el-button></div></template>
    </el-drawer>
  </section>
</template>

<style scoped>
.material-caption{margin:0}.material-filters{display:flex;align-items:center;gap:12px;margin:18px 0;flex-wrap:wrap}.material-filters>.el-input{width:210px;margin-left:auto}.material-layout{display:grid;grid-template-columns:280px minmax(0,1fr);border:1px solid var(--cc-border,#e6e6e6);border-radius:10px;overflow:hidden;min-height:440px;background:#fff}.material-list{background:#fafafa;border-right:1px solid var(--cc-border,#e6e6e6);padding:10px;max-height:78vh;overflow:auto}.material-card{text-align:left;display:block;width:100%;padding:16px;border:1px solid transparent;border-radius:8px;background:transparent;color:var(--cc-text,#333);margin-bottom:6px}.material-card:hover{background:#f0f1f3}.material-card.selected{border-color:var(--cc-selected-border,#bdc9e2);background:var(--cc-selected,#eef2fa)}.material-card strong{display:block;font-size:15px;margin:10px 0;overflow-wrap:anywhere}.material-card p{font-size:12px;color:#777;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;white-space:pre-wrap;margin-bottom:10px}.material-card small{font-size:11px;color:#777}.material-meta{display:flex;gap:8px;align-items:center;flex-wrap:wrap;color:#777;font-size:12px}.material-detail{padding:28px;min-width:0;max-height:78vh;overflow:auto}.material-detail>h2{margin:16px 0}.material-placeholder{display:flex;align-items:center;justify-content:center;flex-direction:column;text-align:center}.material-placeholder>h3{margin-top:18px}.material-actions{margin:18px 0;flex-wrap:wrap}.material-actions>.el-button{margin:0}.material-body{white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.9;font-size:14px;padding:8px 0 24px}.material-code{margin-top:20px}.material-code-grid{display:grid;grid-template-columns:155px minmax(0,1fr);border:1px solid #e5e5e5;border-radius:7px;overflow:hidden}.material-code-grid nav{padding:6px;background:#fafafa;border-right:1px solid #e5e5e5}.material-code-grid nav button,.material-file-tabs button{border:0;display:block;width:100%;text-align:left;overflow-wrap:anywhere;padding:9px 8px;background:transparent;font:12px/1.6 monospace;color:#666}.material-code-grid nav button.active,.material-file-tabs button.active{background:var(--cc-selected,#eef2fa);color:var(--cc-primary,#3e5faf)}.material-code-content{min-width:0}.material-code-content>strong{display:block;padding:10px 14px;font-size:12px;font-weight:500;background:#fafafa;border-bottom:1px solid #e5e5e5}.material-code-content pre{margin:0;padding:16px;overflow:auto;max-height:420px;min-height:180px;tab-size:4}.material-file-tabs{display:flex;flex-wrap:wrap;gap:6px;border:1px solid #e5e5e5;padding:6px;margin-bottom:14px}.material-file-tabs button{width:auto;border-radius:4px}.material-file-path{display:flex;gap:8px;width:100%}.material-source-input :deep(textarea){font-family:Consolas,monospace;tab-size:4;line-height:1.7}.material-editor-footer{display:flex;gap:10px;align-items:center;justify-content:flex-end;flex-wrap:wrap}.material-editor-footer .muted{margin-right:auto;font-size:12px}@media(max-width:1100px){.material-layout{grid-template-columns:220px minmax(0,1fr)}.material-detail{padding:18px}.material-code-grid{grid-template-columns:1fr}.material-code-grid nav{display:flex;overflow:auto;border-right:0;border-bottom:1px solid #e5e5e5}.material-code-grid nav button{width:auto;white-space:nowrap}}@media(max-width:800px){.material-layout{grid-template-columns:1fr}.material-list{max-height:230px;border-right:0;border-bottom:1px solid #e5e5e5}.material-detail{max-height:none}.material-filters>.el-input{margin-left:0}.material-editor-footer .muted{width:100%}}
</style>
