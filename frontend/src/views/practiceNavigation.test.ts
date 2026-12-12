import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import type { CachedDraft } from '../composables/draftCache'
import type { Run, WorkspaceData } from '../composables/workspaceTypes'

const mocks = vi.hoisted(() => ({ api: vi.fn(), findDraft: vi.fn(), confirm: vi.fn() }))
vi.mock('../api/client', async original => ({ ...await original<typeof import('../api/client')>(), api: mocks.api, apiList: async (path: string) => mocks.api(path) }))
vi.mock('../session', () => ({ session: { user: { id: 'student', role: 'student', username: 'student', name: '学生' } } }))
vi.mock('../composables/draftCache', () => ({ currentTabId: async () => 'tab', findDraft: mocks.findDraft, writeDraft: async () => {}, removeDraft: async () => {} }))
vi.mock('element-plus', () => ({ ElMessage: { success: vi.fn(), error: vi.fn(), warning: vi.fn() }, ElMessageBox: { confirm: mocks.confirm } }))
vi.mock('../components/CodeEditor.vue', () => ({ default: { name: 'TestEditor', props: ['nodes', 'readonly', 'projectId'], emits: ['change'], template: '<div />' } }))
import StudentHome from './StudentHome.vue'
import WorkspaceView from './WorkspaceView.vue'

const slot = { template: '<div><slot /></div>' }
const button = { emits: ['click'], template: '<button @click="$emit(\'click\')"><slot /></button>' }
const stubs = {
  ElRadioButton: slot, ElRadioGroup: slot, ElButton: button, ElTag: slot, ElAlert: { props: ['title'], template: '<div>{{ title }}<slot /></div>' }, ElSkeleton: slot,
  ElDialog: { template: '<div />' }, ElDrawer: { template: '<div />' }, ElSelect: { template: '<div />' }, ElOption: { template: '<div />' },
  ElCollapse: slot, ElCollapseItem: slot, ElResult: slot, ElInput: { template: '<input />' }, ElFormItem: slot, ElForm: slot, ElEmpty: slot,
}
function workspace(id: string): WorkspaceData {
  return { project: { id, owner_id: 'student', assignment_id: null, name: `练习-${id}`, source_root: 'src', main_class: 'Main', revision: 1 },
    nodes: [{ id: `file-${id}`, project_id: id, parent_id: null, name: 'Main.java', kind: 'file', content: `server-${id}` }], read_only: false }
}
let page: ReturnType<typeof mount> | undefined
beforeEach(() => {
  mocks.api.mockReset(); mocks.findDraft.mockReset(); mocks.confirm.mockReset(); mocks.confirm.mockResolvedValue(undefined)
  mocks.api.mockImplementation(async (path: string) => {
    if (path === '/projects') return ['one', 'two'].map(id => workspace(id).project)
    if (path === '/classes' || path === '/assignments' || path === '/materials/unread') return []
    if (path === '/health') return { runner_enabled: true }
    const match = path.match(/^\/projects\/([^/]+)\/workspace$/)
    if (match) return workspace(match[1]!)
    if (path.includes('/runs?')) return []
    throw new Error(`Unexpected request: ${path}`)
  })
})
afterEach(() => { page?.unmount(); page = undefined })
async function open(path: string) {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/student', component: StudentHome }, { path: '/projects/:id', component: WorkspaceView }] })
  await router.push(path); await router.isReady()
  page = mount(RouterView, { global: { plugins: [router], stubs, directives: { loading: {} } } }); await flushPromises()
  return { router, page }
}

describe('student practice navigation', () => {
  it('opens both saved practices from the student template and returns to the list', async () => {
    const { page, router } = await open('/student')
    expect(page.findAll('.practice-row')).toHaveLength(2)
    await page.findAll('.practice-row')[0]!.findAll('button').find(item => item.text() === '打开 →')!.trigger('click'); await flushPromises()
    expect(router.currentRoute.value.path).toBe('/projects/one')
    expect(page.findComponent({ name: 'TestEditor' }).props('nodes')[0].content).toBe('server-one')
    await router.push('/student'); await flushPromises()
    await page.findAll('.practice-row')[1]!.find('a.project-link').trigger('click'); await flushPromises()
    expect(router.currentRoute.value.path).toBe('/projects/two')
    expect(page.findComponent({ name: 'TestEditor' }).props('nodes')[0].content).toBe('server-two')
    expect(page.findComponent({ name: 'TestEditor' }).props('readonly')).toBe(false)
  })

  it('restores the selected practice cache without carrying files to another route', async () => {
    const cached: CachedDraft = { key: 'student:one:tab', userId: 'student', projectId: 'one', tabId: 'tab', updatedAt: 1, base: workspace('one'),
      operations: [{ seq: 1, operation: { op: 'update', id: 'file-one', content: 'unsaved-one' } }], pendingSave: null, pendingAction: null, nextSeq: 2 }
    mocks.findDraft.mockImplementation(async (_userId: string, id: string) => id === 'one' ? cached : undefined)
    const { page, router } = await open('/projects/one')
    expect(page.findComponent({ name: 'TestEditor' }).props('nodes')[0].content).toBe('unsaved-one')
    await router.push('/projects/two'); await flushPromises()
    expect(mocks.confirm).toHaveBeenCalled()
    expect(page.findComponent({ name: 'TestEditor' }).props('nodes')[0].content).toBe('server-two')
    expect(mocks.findDraft).toHaveBeenLastCalledWith('student', 'two', 'tab')
    expect(page.findAll('[role="tab"]')).toHaveLength(1)
  })

  it('ignores a previous project workspace response after a fast route switch', async () => {
    let release!: (value: WorkspaceData) => void
    const base = mocks.api.getMockImplementation()!
    mocks.api.mockImplementation((path: string) => path === '/projects/one/workspace' ? new Promise(resolve => { release = resolve }) : base(path))
    const { page, router } = await open('/projects/one')
    await router.push('/projects/two'); await flushPromises()
    release(workspace('one')); await flushPromises()
    expect(page.find('.project-title h1').text()).toBe('练习-two')
    expect(page.findComponent({ name: 'TestEditor' }).props('nodes')[0].content).toBe('server-two')
  })

  it('opens the server copy read-only when local recovery is unavailable and restores editing only after cache recovery', async () => {
    mocks.findDraft.mockRejectedValue(new Error('读取本机草稿超时'))
    const { page } = await open('/projects/one')
    expect(mocks.api).toHaveBeenCalledWith('/projects/one/workspace')
    expect(page.findComponent({ name: 'TestEditor' }).props('nodes')[0].content).toBe('server-one')
    expect(page.findComponent({ name: 'TestEditor' }).props('readonly')).toBe(true)
    expect(page.text()).toContain('本机草稿暂不可用')
    expect(page.text()).toContain('原本机副本未删除')
    mocks.findDraft.mockResolvedValue(undefined)
    await page.findAll('button').find(item => item.text() === '重试读取本机草稿')!.trigger('click'); await flushPromises()
    expect(page.findComponent({ name: 'TestEditor' }).props('readonly')).toBe(false)
    expect(page.text()).not.toContain('本机草稿暂不可用')
  })

  it('does not display an old project run when its action finishes after navigation', async () => {
    let release!: (value: Run) => void
    const base = mocks.api.getMockImplementation()!
    mocks.api.mockImplementation((path: string, options?: { method?: string }) => path === '/projects/one/runs' && options?.method === 'POST' ? new Promise(resolve => { release = resolve }) : base(path))
    const { page, router } = await open('/projects/one')
    await page.findAll('button').find(item => item.text() === '运行项目')!.trigger('click'); await flushPromises()
    await router.push('/projects/two'); await flushPromises()
    release({ id: 'old-run', project_id: 'one', submission_id: null, mode: 'manual', status: 'finished', revision: 1, created_at: '2026-10-17T00:00:00Z', result_json: { stdout: 'OLD PROJECT OUTPUT', verdict: 'success' } }); await flushPromises()
    expect(page.find('.project-title h1').text()).toBe('练习-two')
    expect(page.text()).not.toContain('OLD PROJECT OUTPUT')
  })
})
