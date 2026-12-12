import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { WorkspaceData } from '../composables/workspaceTypes'

const mocks = vi.hoisted(() => ({ api: vi.fn(), write: vi.fn(), remove: vi.fn(), findDraft: vi.fn(), user: { id: 'student', role: 'student' } }))
vi.mock('../api/client', async original => ({ ...await original<typeof import('../api/client')>(), api: mocks.api }))
vi.mock('../session', () => ({ session: { user: mocks.user } }))
vi.mock('../composables/draftCache', () => ({ currentTabId: async () => 'tab', findDraft: mocks.findDraft, writeDraft: mocks.write, removeDraft: mocks.remove }))
vi.mock('vue-router', () => ({
  useRoute: () => ({ params: { id: 'project' }, query: {}, path: '/projects/project' }),
  useRouter: () => ({ push: vi.fn() }), onBeforeRouteLeave: vi.fn(), onBeforeRouteUpdate: vi.fn(),
}))
vi.mock('../components/CodeEditor.vue', () => ({ default: { name: 'TestEditor', props: ['nodes', 'readonly'], emits: ['change'], template: '<div />' } }))
const { default: WorkspaceView } = await import('./WorkspaceView.vue')

function workspace(): WorkspaceData {
  return {
    project: { id: 'project', owner_id: 'student', assignment_id: 'assignment', name: '课堂作业', source_root: 'src', main_class: 'Main', revision: 0, help_requested_at: null, help_resolved_at: null },
    nodes: [{ id: 'file', project_id: 'project', parent_id: null, name: 'Main.java', kind: 'file', content: 'initial' }], read_only: false,
  }
}
const button = { emits: ['click'], template: '<button @click="$emit(\'click\')"><slot /></button>' }
const slot = { template: '<div><slot /></div>' }
const stubs = {
  ElButton: button, ElTag: slot, ElAlert: { props: ['title'], template: '<div>{{ title }}<slot /></div>' },
  ElDialog: { template: '<div />' }, ElDrawer: { template: '<div />' }, ElSelect: { template: '<div />' },
  ElOption: { template: '<div />' }, ElCollapse: slot, ElCollapseItem: slot,
  ElResult: slot, ElInput: { template: '<input />' }, ElFormItem: slot, ElForm: slot, ElEmpty: slot,
}
let wrapper: ReturnType<typeof mount> | undefined

beforeEach(() => {
  vi.useFakeTimers()
  mocks.user.id = 'student'; mocks.user.role = 'student'
  mocks.api.mockReset(); mocks.write.mockReset(); mocks.remove.mockReset(); mocks.findDraft.mockReset()
  mocks.write.mockResolvedValue(undefined); mocks.remove.mockResolvedValue(undefined)
  mocks.api.mockImplementation(async (path: string, options?: { method: string }) => {
    if (path === '/projects/project/workspace') {
      const result = workspace()
      if (options?.method === 'PATCH') { result.project.revision = 1; result.nodes[0]!.content = 'updated' }
      return result
    }
    if (path === '/health') return { runner_enabled: true }
    if (path === '/assignments/assignment') return { title: '课堂作业', description: '' }
    if (path === '/projects/project/help') return { ...workspace().project, help_requested_at: '2026-10-10T00:00:00Z' }
    if (path.includes('/runs?') || path.includes('/submissions?')) return []
    throw new Error(`Unexpected request: ${path}`)
  })
})
afterEach(() => { wrapper?.unmount(); vi.useRealTimers() })

async function openWorkspace() {
  wrapper = mount(WorkspaceView, { global: { stubs, directives: { loading: {} } } })
  await flushPromises()
  return wrapper
}

describe('workspace controller state reaches the student UI', () => {
  it('returns to saved after both server save and local backup complete', async () => {
    const page = await openWorkspace()
    expect(page.find('.workspace-status [role="status"]').text()).toBe('已保存到服务器')
    page.findComponent({ name: 'TestEditor' }).vm.$emit('change', 'file', 'updated')
    await flushPromises()
    await vi.advanceTimersByTimeAsync(1000)
    await flushPromises()
    expect(mocks.api).toHaveBeenCalledWith('/projects/project/workspace', expect.objectContaining({ method: 'PATCH' }))
    expect(page.find('.workspace-status [role="status"]').text()).toBe('已保存到服务器')
    expect(page.find('.workspace-status').text()).not.toContain('正在备份到本机')
  })

  it('shows the help badge and cancellation action after an in-place project update', async () => {
    const page = await openWorkspace()
    await page.findAll('button').find(item => item.text() === '申请老师帮助')!.trigger('click')
    await flushPromises()
    expect(page.find('.workspace-status').text()).toContain('已请求教师帮助')
    expect(page.findAll('button').some(item => item.text() === '取消求助')).toBe(true)
  })
})


describe('teacher reads the latest saved draft', () => {
  it('keeps the teacher’s own project read-only after a local recovery failure, including after the refresh interval', async () => {
    mocks.user.id = 'teacher'; mocks.user.role = 'teacher'; mocks.findDraft.mockRejectedValue(new Error('storage blocked'))
    const base = mocks.api.getMockImplementation()!
    mocks.api.mockImplementation(async (path: string, options?: { method: string }) => {
      if (path === '/projects/project/workspace') { const result = workspace(); result.project.owner_id = 'teacher'; return result }
      return base(path, options)
    })
    const page = await openWorkspace()
    expect(page.findComponent({ name: 'TestEditor' }).props('readonly')).toBe(true)
    await vi.advanceTimersByTimeAsync(5000); await flushPromises()
    expect(page.findComponent({ name: 'TestEditor' }).props('readonly')).toBe(true)
    expect(page.text()).toContain('本机草稿暂不可用')
    expect(mocks.write).not.toHaveBeenCalled()
  })

  it('keeps the teacher’s own project editable and does not label it as a student read-only draft', async () => {
    mocks.user.id = 'teacher'; mocks.user.role = 'teacher'
    const base = mocks.api.getMockImplementation()!
    mocks.api.mockImplementation(async (path: string, options?: { method: string }) => {
      if (path === '/projects/project/workspace') {
        const result = workspace(); result.project.owner_id = 'teacher'; result.project.assignment_id = null
        return result
      }
      return base(path, options)
    })
    const page = await openWorkspace()
    expect(page.findComponent({ name: 'TestEditor' }).props('readonly')).toBe(false)
    expect(page.text()).toContain('教师个人练习 · 可编辑')
    expect(page.text()).not.toContain('只读查看 · 每 5 秒刷新')
    expect(page.findAll('button').some(item => item.text() === '运行项目')).toBe(true)
  })

  it('refreshes read-only source and stops polling when the view closes', async () => {
    mocks.user.id = 'teacher'; mocks.user.role = 'teacher'
    let reads = 0
    const base = mocks.api.getMockImplementation()!
    mocks.api.mockImplementation(async (path: string, options?: { method: string }) => {
      if (path === '/projects/project/workspace') {
        reads++
        const result = workspace(); result.read_only = true; result.project.revision = reads
        result.nodes[0]!.content = `saved ${reads}`
        return result
      }
      return base(path, options)
    })
    const page = await openWorkspace()
    expect(page.findComponent({ name: 'TestEditor' }).props('readonly')).toBe(true)
    expect(page.text()).not.toContain('运行项目')
    await vi.advanceTimersByTimeAsync(5000); await flushPromises()
    expect(reads).toBe(2)
    expect(page.findComponent({ name: 'TestEditor' }).props('nodes')[0].content).toBe('saved 2')
    expect(page.text()).toContain('修订 2')
    expect(mocks.write).not.toHaveBeenCalled()
    page.unmount(); wrapper = undefined
    await vi.advanceTimersByTimeAsync(15000)
    expect(reads).toBe(2)
  })

  it('clears the teacher view and stops polling when membership access is revoked', async () => {
    mocks.user.id = 'teacher'; mocks.user.role = 'teacher'
    let reads = 0
    const base = mocks.api.getMockImplementation()!
    mocks.api.mockImplementation(async (path: string, options?: { method: string }) => {
      if (path === '/projects/project/workspace') {
        if (++reads > 1) throw Object.assign(new Error('资源不存在或不可访问'), { status: 404 })
        const result = workspace(); result.read_only = true; return result
      }
      return base(path, options)
    })
    const page = await openWorkspace()
    await vi.advanceTimersByTimeAsync(5000); await flushPromises()
    expect(page.findComponent({ name: 'TestEditor' }).exists()).toBe(false)
    await vi.advanceTimersByTimeAsync(15000)
    expect(reads).toBe(2)
  })
})
