<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue';
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute, useRouter } from 'vue-router';
import { ElMessage, ElMessageBox } from 'element-plus';
import { api, apiList, errorMessage, formatDate, runLabel } from '../api/client';
import { session } from '../session';
import FileTree from '../components/FileTree.vue';
import ClassMaterials from '../components/ClassMaterials.vue';
import TemplateUpdate from '../components/TemplateUpdate.vue';
import type { Assignment, Classroom } from '../api/types';
import CodeEditor from '../components/CodeEditor.vue';
import RunResults from '../components/RunResults.vue';
import { currentTabId, findDraft, removeDraft, writeDraft } from '../composables/draftCache';
import { WorkspaceSync } from '../composables/workspaceSync';
import { useRunSelection } from '../composables/runSelection';
import { applyOperations, nodePath, parseDiagnostics, snapshotWorkspace, type Diagnostic, type Operation, type Project, type Run, type Submission, type SubmissionSummary, type WorkspaceData, type WorkspaceNode } from '../composables/workspaceTypes';

const route = useRoute(); const router = useRouter();
const sync = shallowRef<WorkspaceSync | null>(null); const version = ref(0);
const readonlyData = ref<WorkspaceData | null>(null); const loading = ref(true); const loadError = ref('');
const online = ref(navigator.onLine); const runnerEnabled = ref(false); const runnerChecked = ref(false);
const selected = ref<string | null>(null); const activeFile = ref<string | null>(null); const tabs = ref<string[]>([]);
const stdin = ref(''); const runs = ref<Run[]>([]);
const { run: activeRun, loading: runLoading, error: runError, select: selectRunDetail, reset: resetRun } = useRunSelection(id => api<Run>(`/runs/${id}`));
const submissions = ref<SubmissionSummary[]>([]); const snapshot = ref<Submission | null>(null);
const moreSubmissions = ref(false); const historyLoading = ref(false);
const historyOpen = ref(false); const settingsOpen = ref(false); const conflictOpen = ref(false);
const sourceRoot = ref('src'); const mainClass = ref('Main');
const editor = ref<InstanceType<typeof CodeEditor>>();
const nodeDialog = ref(false); const nodeMode = ref<'file' | 'directory' | 'rename' | 'move'>('file');
const nodeName = ref(''); const parentId = ref(''); const nodeError = ref('');
const assignment = ref<Assignment | null>(null);
const offlineCopy = ref<WorkspaceData | null>(null);
let assignmentTimer: ReturnType<typeof setInterval> | undefined;
async function refreshAssignment() {
  const id = data.value?.project.assignment_id;
  const current = generation;
  if (!id || document.hidden || !online.value) return;
  try {
    const latest = await api<Assignment>(`/assignments/${id}`);
    if (current === generation && latest.revision >= (assignment.value?.revision ?? 0)) assignment.value = latest;
  } catch { /* Keep the current workspace during a network interruption. */ }
}
const materialsOpen = ref(false); const materialClasses = ref<Classroom[]>([]); const materialsClassId = ref(''); const materialsError = ref('');
const materialsClass = computed(() => materialClasses.value.find(item => item.id === materialsClassId.value));
async function showMaterials() {
  materialsOpen.value = true; materialsError.value = '';
  try { materialClasses.value = await apiList<Classroom>('/classes'); if (!materialClasses.value.some(item => item.id === materialsClassId.value)) materialsClassId.value = (assignment.value as { class_id?: string } | null)?.class_id || materialClasses.value[0]?.id || '' }
  catch (failure) { materialsError.value = errorMessage(failure) }
}
const descriptionOpen = ref(false); const helpBusy = ref(false);
const readonlyRefreshError = ref('');
const cacheWarning = ref('');
let pollTimer: ReturnType<typeof setTimeout> | undefined; let generation = 0;
let readonlyTimer: ReturnType<typeof setTimeout> | undefined;
let explicitLogout = false;

// WorkspaceSync mutates its own plain fields. Return a fresh view snapshot so
// Vue propagates saving/cache/action updates even when the controller is unchanged.
const state = computed(() => { version.value; return sync.value ? { ...sync.value } : null; });
const data = computed(() => {
  version.value;
  const current = readonlyData.value ?? sync.value?.current ?? null;
  return current ? { ...current, project: { ...current.project } } : null;
});
const readOnly = computed(() => !!data.value?.read_only || !!snapshot.value || !!assignment.value?.archived_at);
const dirty = computed(() => { version.value; return !!sync.value?.dirty; });
const teacher = computed(() => session.user?.role === 'teacher');
const teacherOwnProject = computed(() => teacher.value && data.value?.project.owner_id === session.user?.id);
const viewingStudent = computed(() => teacher.value && !teacherOwnProject.value && !!data.value && !snapshot.value);
const selectedNode = computed(() => data.value?.nodes.find(n => n.id === selected.value));
const openFiles = computed(() => tabs.value.map(id => data.value?.nodes.find(n => n.id === id)).filter((n): n is WorkspaceNode => !!n && n.kind === 'file'));
const directories = computed(() => data.value?.nodes.filter(n => n.kind === 'directory').map(n => ({ id: n.id, path: nodePath(n, data.value!.nodes) })).sort((a, b) => a.path.localeCompare(b.path)) ?? []);
const diagnostics = computed(() => parseDiagnostics(activeRun.value?.result_json?.compile_output ?? '', data.value?.nodes ?? []));
const currentDiagnostics = computed(() => activeRun.value?.revision === data.value?.project.revision && !dirty.value ? diagnostics.value : []);
const helpActive = computed(() => !!data.value?.project.help_requested_at && (!data.value?.project.help_resolved_at || new Date(data.value.project.help_requested_at) > new Date(data.value.project.help_resolved_at)));
const saveStatus = computed(() => {
  if (readOnly.value) return '只读';
  if (state.value?.conflict) return '版本冲突 · 本地内容已保留';
  if (state.value?.saving) return '保存中…';
  if (state.value?.cacheError) return '本机备份失败';
  if (state.value?.cachePending) return '正在备份到本机…';
  if (dirty.value) return online.value ? (state.value?.error ? '保存失败 · 等待重试' : '未保存 · 本机已备份') : '离线 · 仅保存在本机';
  return '已保存到服务器';
});

function notify(error: unknown) { ElMessage.error(errorMessage(error)); }
function selectNode(id: string) {
  selected.value = id || null;
  if (data.value?.nodes.find(n => n.id === id)?.kind === 'file') {
    if (!tabs.value.includes(id)) tabs.value.push(id); activeFile.value = id;
  }
}
function closeTab(id: string) { tabs.value = tabs.value.filter(t => t !== id); if (activeFile.value === id) activeFile.value = tabs.value[tabs.value.length - 1] ?? null; }
function changed() { version.value++; }
function makeSync(initial: WorkspaceData, userId: string, tabId: string) {
  const id = initial.project.id;
  return new WorkspaceSync(userId, id, tabId, initial, {
    fetch: () => api<WorkspaceData>(`/projects/${id}/workspace`),
    save: ({ through: _through, ...body }) => api<WorkspaceData>(`/projects/${id}/workspace`, { method: 'PATCH', body }),
    action: (kind, body) => api(`/projects/${id}/${kind === 'run' ? 'runs' : 'submissions'}`, { method: 'POST', body }),
  }, { write: writeDraft, remove: removeDraft }, changed);
}

async function load() {
  const loadGeneration = ++generation; clearTimeout(pollTimer); clearTimeout(readonlyTimer); readonlyRefreshError.value = ''; sync.value?.dispose(); sync.value = null;
  readonlyData.value = null; snapshot.value = null; runs.value = []; submissions.value = []; resetRun();
  cacheWarning.value = '';
  tabs.value = []; activeFile.value = null; selected.value = null; assignment.value = null; offlineCopy.value = null;
  stdin.value = ''; moreSubmissions.value = false; historyLoading.value = false;
  historyOpen.value = false; settingsOpen.value = false; conflictOpen.value = false; nodeDialog.value = false; descriptionOpen.value = false; materialsOpen.value = false;
  loading.value = true; loadError.value = ''; runnerChecked.value = false; runnerEnabled.value = false;
  const id = String(route.params.id); const userId = session.user?.id;
  if (!userId) { loadError.value = '请先登录后打开项目'; loading.value = false; return; }
  try {
    // Start the server request immediately; local recovery must not prevent it.
    const remoteRequest = api<WorkspaceData>(`/projects/${id}/workspace`);
    void remoteRequest.catch(() => {});
    const tabId = await currentTabId();
    let cached; let cacheUnavailable = false;
    try { cached = await findDraft(userId, id, tabId); } catch { cacheUnavailable = true; }
    let remote: WorkspaceData;
    try { remote = await remoteRequest; }
    catch (error) { if ((error as { status?: number }).status === 0 && cached && !route.query.submission) remote = cached.base; else throw error; }
    if (loadGeneration !== generation) return;
    if (route.query.submission) {
      const submission = await api<Submission>(`/submissions/${String(route.query.submission)}`);
      if (loadGeneration !== generation) return;
      if (submission.project_id !== id) throw new Error('该提交不属于当前项目');
      snapshot.value = submission; readonlyData.value = snapshotWorkspace(submission.snapshot_json, remote.project);
      await selectRunDetail(submission.run ?? null, true);
    } else if (remote.read_only) {
      readonlyData.value = remote;
      if (cached && (cached.operations.length || cached.pendingSave)) {
        offlineCopy.value = applyOperations(cached.base, cached.operations.map(entry => entry.operation));
      }
    }
    else if (cacheUnavailable) {
      // Unknown local edits must never be silently replaced by the server copy.
      readonlyData.value = { ...remote, read_only: true };
      cacheWarning.value = '本机草稿暂不可用，当前显示服务器只读版本。为保护尚未同步的内容，暂不启用编辑，原本机副本未删除；请恢复浏览器存储权限后重试，也可导出当前服务器代码。';
    }
    else {
      const next = makeSync(remote, userId, tabId);
      if (cached) next.restore(cached);
      sync.value = next; changed();
      if (cached && !next.conflict && !next.pendingAction) next.schedule();
    }
    if (loadGeneration !== generation) return;
    const files = data.value?.nodes.filter(n => n.kind === 'file') ?? [];
    const first = files.find(n => n.name === 'Main.java') ?? files[0]; if (first) selectNode(first.id);
    loading.value = false;
    const project = data.value!.project;
    const results = await Promise.allSettled([
      api<{ runner_enabled: boolean }>('/health'),
      api<Run[]>(`/projects/${id}/runs?limit=30`),
      project.assignment_id ? api<SubmissionSummary[]>(`/projects/${id}/submissions?limit=20`) : Promise.resolve([] as SubmissionSummary[]),
      project.assignment_id ? api<typeof assignment.value>(`/assignments/${project.assignment_id}`) : Promise.resolve(null),
    ]);
    if (loadGeneration !== generation) return;
    const health = results[0]; if (health.status === 'fulfilled') { runnerChecked.value = true; runnerEnabled.value = health.value.runner_enabled; }
    const runResult = results[1]; if (runResult.status === 'fulfilled') { runs.value = runResult.value; if (!snapshot.value) void chooseRun(runs.value[0] ?? null); }
    const historyResult = results[2]; if (historyResult.status === 'fulfilled') { submissions.value = historyResult.value; moreSubmissions.value = historyResult.value.length === 20; }
    const assignmentResult = results[3]; if (assignmentResult.status === 'fulfilled') assignment.value = assignmentResult.value;
    schedulePoll();
    scheduleReadonlyRefresh();
  } catch (error) { if (loadGeneration === generation) { loadError.value = errorMessage(error); loading.value = false; } }
}

async function retryLocalDraft() { if (await confirmLeave()) await load(); }

function scheduleReadonlyRefresh() {
  clearTimeout(readonlyTimer);
  if (!viewingStudent.value || !readonlyData.value || snapshot.value) return;
  const currentGeneration = generation;
  const id = String(route.params.id);
  readonlyTimer = setTimeout(async () => {
    try {
      if (document.visibilityState === 'visible') {
        const remote = await api<WorkspaceData>(`/projects/${id}/workspace`);
        if (currentGeneration !== generation) return;
        readonlyData.value = remote; readonlyRefreshError.value = '';
        tabs.value = tabs.value.filter(tab => remote.nodes.some(n => n.id === tab && n.kind === 'file'));
        if (!remote.nodes.some(n => n.id === activeFile.value)) {
          activeFile.value = tabs.value[0] ?? null;
          if (!activeFile.value) { const first = remote.nodes.find(n => n.kind === 'file'); if (first) selectNode(first.id); }
        }
        if (!remote.nodes.some(n => n.id === selected.value)) selected.value = activeFile.value;
        const records = await api<Run[]>(`/projects/${id}/runs?limit=30`);
        if (currentGeneration !== generation) return;
        const followingLatest = !activeRun.value || activeRun.value.id === runs.value[0]?.id;
        runs.value = records;
        if (followingLatest && records[0]?.id !== activeRun.value?.id) await chooseRun(records[0] ?? null);
      }
    } catch (error) {
      if (currentGeneration !== generation) return;
      if ([401, 403, 404].includes((error as { status?: number }).status ?? 0)) {
        readonlyData.value = null; loadError.value = errorMessage(error); return;
      }
      readonlyRefreshError.value = '暂时无法刷新，当前显示上次读取的草稿。';
    }
    if (currentGeneration === generation) scheduleReadonlyRefresh();
  }, 5000);
}

async function chooseRun(run: Run | null, isDetail = false) {
  clearTimeout(pollTimer);
  await selectRunDetail(run, isDetail);
  schedulePoll();
}

function schedulePoll() {
  clearTimeout(pollTimer);
  if (activeRun.value && !['finished', 'platform_error'].includes(activeRun.value.status)) {
    const id = activeRun.value.id; const currentGeneration = generation;
    pollTimer = setTimeout(async () => {
      try {
        const run = await api<Run>(`/runs/${id}`);
        if (generation !== currentGeneration || activeRun.value?.id !== id) return;
        await selectRunDetail(run, true); runs.value = runs.value.map(r => r.id === id ? run : r);
        if (['finished', 'platform_error'].includes(run.status) && data.value?.project.assignment_id) {
          const latest = await api<SubmissionSummary[]>(`/projects/${data.value.project.id}/submissions?limit=20`);
          if (generation !== currentGeneration || activeRun.value?.id !== id) return;
          const known = new Set(latest.map(s => s.id));
          submissions.value = [...latest, ...submissions.value.filter(s => !known.has(s.id))];
        }
      } catch (error) { if ((error as { status?: number }).status === 401 || (error as { status?: number }).status === 403) return; }
      if (generation === currentGeneration) schedulePoll();
    }, 1200);
  }
}

function editContent(id: string, content: string) { sync.value?.edit([{ op: 'update', id, content }]); }
async function save() { try { await sync.value?.save(); } catch (error) { notify(error); } }
async function perform(kind: 'run' | 'submit') {
  if (!sync.value || !online.value) return;
  const controller = sync.value; const actionGeneration = generation;
  try {
    if (kind === 'run') {
      const run = await controller.action<Run>('run', stdin.value);
      if (actionGeneration !== generation) return;
      runs.value = [run, ...runs.value.filter(r => r.id !== run.id)]; await chooseRun(run, true);
    } else {
      const submission = await controller.action<Submission>('submit');
      if (actionGeneration !== generation) return;
      submissions.value = [submission, ...submissions.value.filter(s => s.id !== submission.id)];
      if (submission.run) await chooseRun(submission.run, true);
      ElMessage.success(`提交 #${submission.number} 已受理，代码已冻结${submission.is_late ? '（补交）' : ''}`);
    }
  } catch (error) { if (actionGeneration === generation) notify(error); }
}
async function abandonAction() {
  try {
    await ElMessageBox.confirm('上次请求可能已被服务器受理。请先查看运行／提交历史；取消后再次操作会产生新的请求。确定清除此待确认请求吗？', '取消待确认请求', { type: 'warning', confirmButtonText: '已核对历史，清除', cancelButtonText: '保留并重试' });
    await sync.value?.discardPendingAction();
  } catch { /* user retained pending action */ }
}

function openNodeDialog(mode: typeof nodeMode.value) {
  nodeMode.value = mode; nodeError.value = '';
  const node = selectedNode.value;
  nodeName.value = mode === 'rename' || mode === 'move' ? node?.name ?? '' : '';
  parentId.value = mode === 'rename' || mode === 'move' ? node?.parent_id ?? '' : node?.kind === 'directory' ? node.id : node?.parent_id ?? '';
  nodeDialog.value = true;
}
function applyNode() {
  const name = nodeName.value.trim(); const parent = parentId.value || null; const nodes = data.value?.nodes ?? [];
  if (!name || name.length > 100 || /[\\/\x00-\x1f\x7f]/.test(name) || name === '.' || name === '..') { nodeError.value = '名称须为 1–100 个字符，不能包含路径分隔符、控制字符、. 或 ..'; return; }
  const editing = nodeMode.value === 'rename' || nodeMode.value === 'move'; const node = selectedNode.value;
  if (nodes.some(n => n.parent_id === parent && n.name === name && (!editing || n.id !== node?.id))) { nodeError.value = '目标目录已有同名文件或目录'; return; }
  if (editing && node?.kind === 'directory') {
    let current = parent; const seen = new Set<string>();
    while (current) { if (current === node.id) { nodeError.value = '不能移动到自身或子目录'; return; } if (seen.has(current)) break; seen.add(current); current = nodes.find(n => n.id === current)?.parent_id ?? null; }
  }
  const operations: Operation[] = [];
  if (editing && node) {
    const oldPath = nodePath(node, nodes);
    const newPath = parent ? `${nodePath(nodes.find(n => n.id === parent)!, nodes)}/${name}` : name;
    operations.push({ op: 'move', id: node.id, parent_id: parent, name });
    const root = data.value!.project.source_root;
    if (node.kind === 'directory' && (root === oldPath || root.startsWith(`${oldPath}/`))) operations.push({ op: 'configure', source_root: newPath + root.slice(oldPath.length), main_class: data.value!.project.main_class });
  } else {
    const id = crypto.randomUUID(); operations.push({ op: 'create', id, parent_id: parent, name, kind: nodeMode.value as 'file' | 'directory', ...(nodeMode.value === 'file' ? { content: '' } : {}) });
    sync.value?.edit(operations); nodeDialog.value = false; selectNode(id); return;
  }
  sync.value?.edit(operations); nodeDialog.value = false;
}
async function removeNode() {
  const node = selectedNode.value; if (!node || !data.value) return;
  const path = nodePath(node, data.value.nodes); const source = data.value.project.source_root;
  if (node.kind === 'directory' && (source === path || source.startsWith(`${path}/`))) { ElMessage.warning('请先在项目设置中切换源码目录，再删除当前源码目录'); return; }
  try {
    await ElMessageBox.confirm(`删除“${path}”${node.kind === 'directory' ? '及其中全部文件、子目录' : ''}？此操作会同步到草稿；已提交快照不受影响。`, '确认删除', { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' });
    sync.value?.edit([{ op: 'delete', id: node.id }]); selected.value = null;
    tabs.value = tabs.value.filter(id => data.value?.nodes.some(n => n.id === id));
    if (activeFile.value && !tabs.value.includes(activeFile.value)) activeFile.value = tabs.value[0] ?? null;
  } catch { /* cancelled */ }
}
function openSettings() { sourceRoot.value = data.value?.project.source_root ?? 'src'; mainClass.value = data.value?.project.main_class ?? 'Main'; settingsOpen.value = true; }
function applySettings() {
  if (!mainClass.value.trim()) { ElMessage.warning('请输入主类，例如 demo.Main'); return; }
  sync.value?.edit([{ op: 'configure', source_root: sourceRoot.value, main_class: mainClass.value.trim() }]); settingsOpen.value = false;
}
function exportCopy(which: 'local' | 'server' | 'offline' = 'local') {
  const copy = which === 'offline' ? offlineCopy.value : which === 'server' ? state.value?.conflict : data.value;
  if (!copy) return;
  const contents = { project: copy.project, nodes: copy.nodes.map(n => ({ path: nodePath(n, copy.nodes), kind: n.kind, ...(n.kind === 'file' ? { content: n.content ?? '' } : {}) })) };
  const url = URL.createObjectURL(new Blob([JSON.stringify(contents, null, 2)], { type: 'application/json' }));
  const a = document.createElement('a'); a.href = url; a.download = `${copy.project.name}-${which}-r${copy.project.revision}.json`; a.click(); URL.revokeObjectURL(url);
}
async function resolveConflict(choice: 'server' | 'local') {
  try {
    await ElMessageBox.confirm(choice === 'local' ? '确认已比较两份副本？将以当前本地完整文件树覆盖最新服务器草稿。历史提交保持不变。' : '确认放弃当前本地未同步修改，改用服务器文件树？建议先导出本地副本。', '确认处理冲突', { type: 'warning', confirmButtonText: '确认', cancelButtonText: '继续比较' });
    await sync.value?.resolveConflict(choice); conflictOpen.value = false; tabs.value = []; activeFile.value = null;
    const file = data.value?.nodes.find(n => n.kind === 'file'); if (file) selectNode(file.id);
  } catch (error) { if (error instanceof Error) notify(error); }
}
async function locate(diagnostic: Diagnostic) {
  const file = data.value?.nodes.find(n => nodePath(n, data.value!.nodes) === diagnostic.path);
  if (file) { selectNode(file.id); await nextTick(); editor.value?.reveal(diagnostic.line); }
}
async function requestHelp(action: 'request' | 'cancel' | 'resolve') {
  if (!data.value) return; helpBusy.value = true;
  try {
    const project = await api<Project>(`/projects/${data.value.project.id}/help`, { method: 'PUT', body: { action } });
    if (sync.value) { const help = { help_requested_at: project.help_requested_at, help_resolved_at: project.help_resolved_at }; Object.assign(sync.value.base.project, help); Object.assign(sync.value.current.project, help); changed(); }
    if (readonlyData.value) readonlyData.value.project = { ...readonlyData.value.project, help_requested_at: project.help_requested_at, help_resolved_at: project.help_resolved_at };
    ElMessage.success(action === 'request' ? '已向教师申请帮助' : action === 'resolve' ? '已标记处理' : '已取消求助');
  } catch (error) { notify(error); } finally { helpBusy.value = false; }
}
function viewSubmission(submission: SubmissionSummary) { historyOpen.value = false; void router.push({ path: route.path, query: { ...route.query, submission: submission.id } }); }
function returnToDraft() { const { submission: _submission, ...query } = route.query; void router.push({ path: route.path, query }); }
async function refreshHistory() {
  if (!data.value) return;
  const id = data.value.project.id; const currentGeneration = generation;
  try {
    const [history, records] = await Promise.all([data.value.project.assignment_id ? api<SubmissionSummary[]>(`/projects/${id}/submissions?limit=20`) : Promise.resolve([]), api<Run[]>(`/projects/${id}/runs?limit=30`)]);
    if (currentGeneration !== generation) return;
    submissions.value = history; moreSubmissions.value = history.length === 20; runs.value = records;
  } catch (error) { if (currentGeneration === generation) notify(error); }
}
async function loadMoreSubmissions() {
  if (!data.value || historyLoading.value) return;
  const id = data.value.project.id; const currentGeneration = generation;
  historyLoading.value = true;
  try {
    const page = await api<SubmissionSummary[]>(`/projects/${id}/submissions?limit=20&offset=${submissions.value.length}`);
    if (currentGeneration !== generation) return;
    const known = new Set(submissions.value.map(s => s.id)); submissions.value.push(...page.filter(s => !known.has(s.id)));
    moreSubmissions.value = page.length === 20;
  } catch (error) { if (currentGeneration === generation) notify(error); } finally { if (currentGeneration === generation) historyLoading.value = false; }
}
async function confirmLeave() {
  if (explicitLogout) return true;
  if (!sync.value?.needsAttention) return true;
  try {
    await sync.value.persist();
    if (!session.user) return true;
    await ElMessageBox.confirm('还有未同步修改或待确认请求。本机副本已保留；换用其他电脑将无法恢复这些内容。确定离开？', '尚未同步', { type: 'warning', confirmButtonText: '保留本机副本并离开', cancelButtonText: '继续编辑' });
    return true;
  } catch { return false; }
}
function beforeUnload(event: BeforeUnloadEvent) { if (sync.value?.needsAttention) { event.preventDefault(); event.returnValue = ''; } }
function networkChanged() { online.value = navigator.onLine; if (online.value) { void refreshAssignment(); sync.value?.schedule(); api<{ runner_enabled: boolean }>('/health').then(h => { runnerEnabled.value = h.runner_enabled; runnerChecked.value = true; }).catch(() => {}); } }
function hotkey(event: KeyboardEvent) { if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 's') { event.preventDefault(); if (!readOnly.value) void save(); } }
function onExplicitLogout(event: Event) {
  explicitLogout = true;
  const detail = (event as CustomEvent<{ waitUntil: Promise<void>[] }>).detail;
  if (sync.value) { const done = sync.value.disposeAndFlush(); detail?.waitUntil.push(done); }
}
onBeforeRouteLeave(confirmLeave); onBeforeRouteUpdate(confirmLeave);
watch(() => [route.params.id, route.query.submission], load);
watch(() => session.user?.id, async (userId, previousUserId) => {
  if (!userId || !previousUserId || userId === previousUserId) return;
  // Cookies are shared across tabs. A newly verified account must never inherit the old editor's content.
  const previous = sync.value;
  if (previous) await previous.persist().catch(() => {});
  previous?.dispose(); sync.value = null; readonlyData.value = null;
  await load();
});
onMounted(() => {
  assignmentTimer = setInterval(refreshAssignment, 30000);
  window.addEventListener('focus', refreshAssignment);

  void load(); window.addEventListener('beforeunload', beforeUnload); window.addEventListener('online', networkChanged); window.addEventListener('offline', networkChanged); window.addEventListener('keydown', hotkey); window.addEventListener('classroom:explicit-logout', onExplicitLogout); });
onBeforeUnmount(() => {
  clearInterval(assignmentTimer);
  window.removeEventListener('focus', refreshAssignment);

  generation++; resetRun(); sync.value?.dispose(); clearTimeout(pollTimer); clearTimeout(readonlyTimer); window.removeEventListener('beforeunload', beforeUnload); window.removeEventListener('online', networkChanged); window.removeEventListener('offline', networkChanged); window.removeEventListener('keydown', hotkey); window.removeEventListener('classroom:explicit-logout', onExplicitLogout); });
</script>

<template>
  <div v-if="loading" class="workspace-loading" v-loading="true">正在打开项目…</div>
  <el-result v-else-if="loadError" icon="error" title="无法打开项目" :sub-title="loadError"><template #extra><el-button @click="load">重试</el-button><el-button @click="router.push('/')">返回首页</el-button></template></el-result>
  <main v-else-if="data" class="workspace">
    <header class="workspace-header">
      <div class="project-title"><el-button text @click="router.push(teacher && route.query.class ? { path: '/teacher', query: { class: String(route.query.class), student: String(route.query.student || ''), tab: teacherOwnProject ? 'assignments' : 'practices' } } : '/')">← 工作台</el-button><div><h1>{{ assignment?.title || data.project.name }}</h1><p>{{ snapshot ? `提交 #${snapshot.number} · ${formatDate(snapshot.submitted_at)}` : teacherOwnProject ? (data.project.assignment_id ? '教师作答' : '教师个人练习') + (readOnly ? ' · 只读' : ' · 可编辑') : teacher ? '教师查看 · 最近保存的草稿' : data.project.assignment_id ? '作业项目' : '个人练习 · 任课教师可查看' }}<span>修订 {{ data.project.revision }} · Java 17</span></p></div></div>
      <div class="workspace-actions">
        <el-button @click="showMaterials">课堂资料</el-button><el-button v-if="assignment" @click="descriptionOpen = true">题目</el-button>
        <el-button @click="historyOpen = true; refreshHistory()">历史记录</el-button>
        <el-button @click="openSettings">项目设置</el-button>
        <template v-if="!readOnly">
          <el-button :loading="state?.saving" :disabled="!!state?.pendingAction || !!state?.conflict" @click="save">保存</el-button>
          <el-button type="primary" plain :loading="state?.acting && state?.pendingAction?.kind === 'run'" :disabled="!online || !runnerEnabled || !!state?.conflict || (!!state?.pendingAction && state.pendingAction.kind !== 'run')" @click="perform('run')">{{ state?.pendingAction?.kind === 'run' ? '重试原运行' : '运行项目' }}</el-button>
          <el-button v-if="data.project.assignment_id" type="primary" :loading="state?.acting && state?.pendingAction?.kind === 'submit'" :disabled="!online || !!state?.conflict || (!!state?.pendingAction && state.pendingAction.kind !== 'submit')" @click="perform('submit')">{{ state?.pendingAction?.kind === 'submit' ? '重试原提交' : '正式提交' }}</el-button>
        </template>
        <el-button v-else-if="snapshot" @click="returnToDraft">返回当前草稿</el-button>
        <el-button v-else @click="load">刷新草稿</el-button>
      </div>
    </header>

    <el-alert v-if="assignment?.archived_at" :title="assignment.deleted_at ? '老师已撤下作业，当前只读。' : '作业已归档，当前只读。'" :closable="false" />
    <el-alert v-if="offlineCopy || (readOnly && dirty)" title="还有本机未同步修改，请先导出保留。" type="warning" :closable="false">
      <el-button link @click="exportCopy(offlineCopy ? 'offline' : 'local')">导出本机未同步副本</el-button>
    </el-alert>
    <TemplateUpdate v-if="assignment && !teacher && !snapshot" :assignment="assignment" :version="data.project.template_version || 1" />
    <div class="workspace-status"><span :class="{ warning: dirty || state?.conflict, error: state?.cacheError }" role="status">{{ saveStatus }}</span><span>源码：{{ data.project.source_root || '项目根目录' }} · 主类：{{ data.project.main_class }}</span><div class="status-right"><el-tag v-if="helpActive" type="warning" size="small">已请求教师帮助</el-tag><el-button v-if="data.project.assignment_id && !snapshot && !readOnly" text size="small" :loading="helpBusy" @click="requestHelp(helpActive ? 'cancel' : 'request')">{{ helpActive ? '取消求助' : '申请老师帮助' }}</el-button><el-button v-if="teacher && helpActive && !assignment?.deleted_at" text size="small" :loading="helpBusy" @click="requestHelp('resolve')">标记已处理</el-button><el-button text size="small" @click="exportCopy()">导出代码副本</el-button></div></div>
    <el-alert v-if="!runnerEnabled && !readOnly" :title="runnerChecked ? '运行服务尚未通过启用验证，运行已禁用。仍可编辑、保存和正式提交；自动评测状态以实际结果为准。' : '暂未取得执行服务状态，运行已禁用。'" type="info" :closable="false" show-icon />
    <el-alert v-if="state?.recovered" title="已恢复本机未同步草稿，请确认文件与设置后保存。" type="info" show-icon closable />
    <el-alert v-if="viewingStudent" title="只读查看 · 每 5 秒刷新已保存草稿；学生尚未同步的本机编辑不可见。" type="info" :closable="false" />
    <el-alert v-if="readonlyRefreshError" :title="readonlyRefreshError" type="warning" :closable="false" />
    <el-alert v-if="cacheWarning" :title="cacheWarning" type="warning" :closable="false"><el-button link @click="retryLocalDraft">重试读取本机草稿</el-button><el-button link @click="exportCopy()">导出服务器代码</el-button></el-alert>
    <el-alert v-if="state?.cacheError" :title="state.cacheError" type="error" :closable="false" show-icon />
    <el-alert v-if="state?.error && !state.conflict" :title="state.error" type="error" :closable="false" show-icon />
    <div v-if="state?.conflict" class="conflict-banner"><span>服务器已有新修订。您的文件、目录和项目设置均保留在本机，请比较后选择。</span><el-button size="small" type="warning" @click="conflictOpen = true">处理冲突</el-button></div>
    <div v-if="state?.pendingAction && !state.acting" class="conflict-banner"><span>上次{{ state.pendingAction.kind === 'run' ? '运行' : '提交' }}的受理结果尚未确认。点击上方“重试原{{ state.pendingAction.kind === 'run' ? '运行' : '提交' }}”可确认原请求，避免重复记录；后续编辑暂缓同步。</span><el-button size="small" @click="abandonAction">核对后清除</el-button></div>
    <div v-if="snapshot" class="snapshot-feedback"><strong>提交 #{{ snapshot.number }} · {{ snapshot.is_late ? '补交' : '按时提交' }}</strong><span>{{ snapshot.reviewed_at ? `教师评分：${snapshot.score} / 100` : '待教师批改' }}</span><p v-if="snapshot.feedback">{{ snapshot.feedback }}</p></div>

    <div class="workspace-main">
      <aside class="tree-pane"><FileTree :nodes="data.nodes" :selected="selected" :readonly="readOnly" @select="selectNode" @create="openNodeDialog" @rename="openNodeDialog('rename')" @move="openNodeDialog('move')" @remove="removeNode" /></aside>
      <section class="code-pane">
        <div class="editor-tabs" role="tablist"><div v-for="file in openFiles" :key="file.id" class="editor-tab" :class="{ active: activeFile === file.id }"><button role="tab" :aria-selected="activeFile === file.id" :title="nodePath(file, data.nodes)" @click="selectNode(file.id)">{{ file.name }}</button><button class="close-tab" :aria-label="`关闭 ${file.name}`" @click="closeTab(file.id)">×</button></div><span v-if="!openFiles.length" class="empty-tabs">从左侧选择文件</span></div>
        <div class="editor-area"><CodeEditor ref="editor" :key="`${data.project.id}:${snapshot?.id ?? 'draft'}`" :project-id="`${data.project.id}:${snapshot?.id ?? 'draft'}`" :nodes="data.nodes" :selected="activeFile" :readonly="readOnly" :diagnostics="currentDiagnostics" @change="editContent" /><div v-if="!activeFile" class="editor-empty">选择一个文件开始{{ readOnly ? '查看' : '编辑' }}<small>支持多级目录和单个项目内的多文件 Java</small></div></div>
        <div class="console-header"><strong>运行与测试 <span v-if="runLoading" role="status">· 正在读取结果…</span></strong><el-select v-if="runs.length && !snapshot" :model-value="activeRun?.id" size="small" placeholder="选择运行记录" @update:model-value="(id: string) => chooseRun(runs.find(r => r.id === id) ?? null)"><el-option v-for="run in runs" :key="run.id" :value="run.id" :label="`修订 ${run.revision} · ${runLabel(run)} · ${formatDate(run.created_at)}`" /></el-select></div>
        <el-alert v-if="runError" :title="`读取运行结果失败：${runError}`" type="warning" :closable="false"><el-button link @click="chooseRun(activeRun)">重新读取</el-button></el-alert>
        <div v-if="!readOnly" class="stdin-panel"><label for="run-stdin">标准输入</label><textarea id="run-stdin" v-model="stdin" rows="2" placeholder="程序使用 Scanner 等读取的输入；不需要时留空" maxlength="65536"></textarea></div>
        <RunResults :run="activeRun" :revision="data.project.revision" :dirty="dirty" :diagnostics="diagnostics" :teacher="teacher" @locate="locate" />
      </section>
    </div>

    <el-dialog v-model="nodeDialog" :title="nodeMode === 'file' ? '新建文件' : nodeMode === 'directory' ? '新建目录' : nodeMode === 'rename' ? '重命名' : '移动文件或目录'" width="460px">
      <el-form label-position="top" @submit.prevent="applyNode"><el-form-item label="名称"><el-input v-model="nodeName" autofocus placeholder="例如 Main.java 或 demo" @keyup.enter="applyNode" /></el-form-item><el-form-item label="所在目录"><el-select v-model="parentId" :disabled="nodeMode === 'rename'" style="width:100%"><el-option label="项目根目录" value="" /><el-option v-for="dir in directories" :key="dir.id" :label="dir.path" :value="dir.id" /></el-select></el-form-item><el-alert v-if="nodeError" :title="nodeError" type="error" :closable="false" /></el-form><template #footer><el-button @click="nodeDialog = false">取消</el-button><el-button type="primary" @click="applyNode">确定</el-button></template>
    </el-dialog>
    <el-dialog v-model="settingsOpen" title="项目设置" width="480px"><el-form label-position="top"><el-form-item label="源码目录"><el-select v-model="sourceRoot" :disabled="readOnly" style="width:100%"><el-option label="项目根目录" value="." /><el-option v-for="dir in directories" :key="dir.id" :value="dir.path" :label="dir.path" /></el-select></el-form-item><el-form-item label="完整启动类名"><el-input v-model="mainClass" :disabled="readOnly" placeholder="例如 demo.Main" /></el-form-item><p class="muted">Java 17 · 仅标准库。平台编译源码目录内所有 .java 文件。不支持 Maven、Gradle 或第三方依赖。</p></el-form><template #footer><el-button @click="settingsOpen = false">关闭</el-button><el-button v-if="!readOnly" type="primary" @click="applySettings">保存设置</el-button></template></el-dialog>
    <el-drawer v-model="historyOpen" title="提交与运行记录" size="480px"><el-button size="small" @click="refreshHistory">刷新记录</el-button><h3>正式提交</h3><p v-if="!submissions.length" class="muted">{{ data.project.assignment_id ? '尚无正式提交' : '个人练习无需正式提交' }}</p><article v-for="item in submissions" :key="item.id" class="submission-card"><div><strong>#{{ item.number }}</strong><el-tag v-if="item.is_late" size="small" type="warning">补交</el-tag><span>{{ formatDate(item.submitted_at) }}</span></div><p>修订 {{ item.revision }} · {{ item.run ? runLabel(item.run) : '未安排自动测试' }}</p><p>{{ item.reviewed_at ? `教师评分 ${item.score} / 100` : '待教师批改' }}</p><p v-if="item.feedback" class="feedback-text">{{ item.feedback }}</p><el-button size="small" @click="viewSubmission(item)">查看只读快照</el-button></article><el-button v-if="moreSubmissions" :loading="historyLoading" @click="loadMoreSubmissions">加载更早提交</el-button><h3>最近运行</h3><article v-for="run in runs" :key="run.id" class="run-card"><span>修订 {{ run.revision }} · {{ runLabel(run) }}</span><small>{{ formatDate(run.created_at) }}</small><el-button v-if="!snapshot" size="small" text @click="chooseRun(run); historyOpen = false">查看结果</el-button></article></el-drawer>
    <el-drawer v-model="materialsOpen" title="课堂资料 · 边写边看" size="min(1100px, 96vw)" destroy-on-close><el-alert v-if="materialsError" :title="materialsError" type="error" :closable="false" class="mb-16" /><el-select v-model="materialsClassId" aria-label="选择资料班级" class="mb-16" style="width:260px"><el-option v-for="item in materialClasses" :key="item.id" :value="item.id" :label="item.name" /></el-select><ClassMaterials v-if="materialsClass" :key="materialsClassId" :classroom="materialsClass" :allow-practice="false" /><el-empty v-else-if="!materialsError" description="暂无可查看的班级资料。" /></el-drawer>
    <el-drawer v-model="descriptionOpen" :title="assignment?.title || '作业题目'" size="560px"><div class="assignment-text">{{ assignment?.description }}</div><p v-if="assignment?.deadline" class="muted">截止时间（上海）：{{ formatDate(assignment.deadline) }} · {{ assignment.allow_late ? '允许补交' : '不允许补交' }}</p><h3 v-if="assignment?.tests_json?.length">公开测试样例</h3><article v-for="(test, index) in assignment?.tests_json" :key="index" class="sample"><strong>{{ test.name || `样例 ${index + 1}` }}</strong><p>输入</p><pre>{{ test.stdin || '（空）' }}</pre><p>期望输出</p><pre>{{ test.expected_output || '（空）' }}</pre></article></el-drawer>
    <el-dialog v-model="conflictOpen" title="保留并比较两个版本" width="min(1000px, 94vw)"><p>本地未同步内容不会自动覆盖服务器。可先导出两份完整副本，在下方逐文件核对后明确选择。</p><div class="conflict-columns"><section v-for="copy in [{ name: '本地副本', value: data }, { name: '服务器副本', value: state?.conflict }]" :key="copy.name"><h3>{{ copy.name }} · 修订 {{ copy.value?.project.revision }}</h3><p>源码 {{ copy.value?.project.source_root || '/' }} · 主类 {{ copy.value?.project.main_class }}</p><div class="conflict-files"><details v-for="node in copy.value?.nodes" :key="node.id"><summary>{{ nodePath(node, copy.value!.nodes) }}{{ node.kind === 'directory' ? '/' : '' }}</summary><pre v-if="node.kind === 'file'">{{ node.content }}</pre></details></div></section></div><div class="conflict-downloads"><el-button @click="exportCopy('local')">导出本地副本</el-button><el-button @click="exportCopy('server')">导出服务器副本</el-button></div><template #footer><el-button @click="conflictOpen = false">暂不处理</el-button><el-button @click="resolveConflict('server')">改用服务器版本</el-button><el-button type="warning" @click="resolveConflict('local')">以本地版本覆盖草稿</el-button></template></el-dialog>
  </main>
</template>

<style scoped>
.workspace{background:#ffffff;border:1px solid #e7e7e7;border-radius:12px;overflow:hidden;box-shadow:0 3px 18px #17171706}.workspace-loading{height:500px;text-align:center;padding:70px;color:#727272}.workspace-header{display:flex;justify-content:space-between;align-items:center;gap:16px;padding:17px 20px;flex-wrap:wrap}.project-title{display:flex;align-items:center;gap:12px}.project-title h1{font-size:19px;margin:0 0 6px;font-weight:650;color:#292929}.project-title p{margin:0;font-size:12px;color:#727272}.project-title p span{margin-left:14px}.workspace-actions{display:flex;flex-wrap:wrap;gap:7px}.workspace-actions .el-button+.el-button{margin:0}.workspace-status{min-height:38px;padding:5px 20px;border-block:1px solid #e7e7e7;display:flex;align-items:center;gap:22px;flex-wrap:wrap;font-size:12px;color:#727272;background:#fdfdfd}.workspace-status>span:first-child{color:#686868}.workspace-status>span.warning{color:#696969}.workspace-status>span.error{color:#3d3d3d}.status-right{margin-left:auto;display:flex;align-items:center;gap:5px}.workspace-main{display:grid;grid-template-columns:225px minmax(0,1fr);min-height:650px}.tree-pane{min-width:0}.code-pane{min-width:0;display:flex;flex-direction:column}.editor-tabs{display:flex;overflow-x:auto;border-bottom:1px solid #e7e7e7;background:#f9f9f9;min-height:38px}.editor-tab{display:flex;align-items:center;flex-shrink:0;border-right:1px solid #e7e7e7;color:#727272;border-top:2px solid transparent}.editor-tab.active{background:var(--cc-selected);color:var(--cc-primary);border-top-color:var(--cc-primary)}.editor-tab button{background:transparent;border:0;cursor:pointer;font:12px/1.5 inherit;padding:9px 11px;color:inherit}.editor-tab .close-tab{padding:5px 9px 5px 0;font-size:17px;color:#a1a1a1}.empty-tabs{color:#a1a1a1;font-size:12px;padding:11px}.editor-area{position:relative;height:max(360px,46vh);min-height:320px}.editor-empty{position:absolute;inset:0;background:#ffffff;display:flex;justify-content:center;align-items:center;flex-direction:column;color:#a1a1a1;gap:12px;pointer-events:none}.editor-empty small{font-size:12px}.console-header{border-top:1px solid #e7e7e7;border-bottom:1px solid #e7e7e7;padding:9px 16px;display:flex;align-items:center;justify-content:space-between;gap:15px;font-size:12px;color:#535353}.console-header .el-select{width:320px}.stdin-panel{padding:12px 16px;display:flex;gap:14px;border-bottom:1px solid #f1f1f1;align-items:flex-start}.stdin-panel label{font-size:12px;color:#727272;padding-top:7px;flex:none}.stdin-panel textarea{border:1px solid #e1e1e1;border-radius:5px;resize:vertical;min-height:44px;max-height:180px;flex:1;padding:8px;font:12px/1.5 monospace}.conflict-banner{padding:10px 18px;display:flex;justify-content:space-between;gap:14px;align-items:center;background:#f7f7f7;border-bottom:1px solid #e0e0e0;font-size:13px;color:#606060}.snapshot-feedback{padding:14px 20px;background:#f5f5f5;display:flex;gap:18px;flex-wrap:wrap;font-size:13px;color:#4c4c4c}.snapshot-feedback p{width:100%;margin:0;white-space:pre-wrap}.muted{color:#868686;font-size:13px;line-height:1.7}.submission-card{padding:15px;margin:14px 0;border:1px solid #e7e7e7;border-radius:8px;font-size:13px}.submission-card>div{display:flex;gap:10px;align-items:center}.submission-card>div>span:last-child{margin-left:auto;color:#868686;font-size:12px}.submission-card p{color:#727272}.feedback-text,.assignment-text{white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.8}.run-card{display:flex;gap:8px;flex-wrap:wrap;border-bottom:1px solid #f1f1f1;padding:12px 0;font-size:12px;align-items:center}.run-card small{color:#a1a1a1}.sample{padding:15px 0;border-bottom:1px solid #e7e7e7;font-size:13px}.sample pre,.conflict-files pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#fafafa;padding:10px;font:12px/1.6 monospace}.conflict-columns{display:grid;grid-template-columns:1fr 1fr;gap:18px}.conflict-columns section{min-width:0}.conflict-columns h3{font-size:14px}.conflict-columns p{font-size:12px;color:#727272}.conflict-files{max-height:350px;overflow:auto;border:1px solid #e7e7e7;padding:10px}.conflict-files details{padding:6px 0;font-size:12px}.conflict-files summary{cursor:pointer;overflow-wrap:anywhere}.conflict-downloads{display:flex;justify-content:center;gap:16px;margin-top:18px}@media(max-width:1000px){.workspace-main{grid-template-columns:190px minmax(0,1fr)}.workspace-header{padding:14px}.project-title .el-button{padding:6px}.workspace-actions{gap:5px}.workspace-actions .el-button{padding:8px}.workspace-status{gap:10px;padding:6px 12px}}@media(max-width:700px){.workspace-main{grid-template-columns:150px minmax(0,1fr)}.workspace-status>span:nth-child(2){display:none}.console-header .el-select{width:180px}.stdin-panel{flex-direction:column;gap:4px}.stdin-panel textarea{width:100%;box-sizing:border-box}.conflict-columns{grid-template-columns:1fr}}
</style>
