import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({ api: vi.fn(), apiList: vi.fn(), push: vi.fn(), prompt: vi.fn(), confirm: vi.fn() }))
vi.mock('../api/client', async original => ({ ...await original<typeof import('../api/client')>(), api: mocks.api, apiList: mocks.apiList }))
vi.mock('../session', () => ({ session: { user: { id: 'teacher', role: 'teacher' } } }))
vi.mock('vue-router', () => ({ useRouter: () => ({ push: mocks.push }) }))
vi.mock('element-plus', () => ({ ElMessage: { success: vi.fn(), error: vi.fn() }, ElMessageBox: { prompt: mocks.prompt, confirm: mocks.confirm } }))
import PersonalPractices from './PersonalPractices.vue'

const button = { emits: ['click'], template: '<button @click="$emit(\'click\')"><slot /></button>' }
const stubs = { ElButton: button, ElAlert: { props: ['title'], template: '<div>{{ title }}<slot /></div>' }, RouterLink: { props: ['to'], template: '<a :href="to"><slot /></a>' } }
function project(id: string, owner_id = 'teacher', assignment_id: string | null = null) { return { id, owner_id, assignment_id, name: id, updated_at: '2026-10-17T00:00:00Z', revision: 5 } }
beforeEach(() => {
  mocks.api.mockReset(); mocks.apiList.mockReset(); mocks.push.mockReset(); mocks.prompt.mockReset(); mocks.confirm.mockReset()
  mocks.apiList.mockResolvedValue([project('teacher-if-else'), project('student-practice', 'student'), project('teacher-assignment', 'teacher', 'assignment')])
})
async function open() { const page = mount(PersonalPractices, { global: { stubs } }); await flushPromises(); return page }

describe('teacher personal practice entry', () => {
  it('lists only the current teacher’s personal projects and reopens a saved project', async () => {
    const page = await open()
    expect(mocks.apiList).toHaveBeenCalledWith('/projects')
    expect(page.findAll('.practice-row')).toHaveLength(1)
    expect(page.text()).toContain('teacher-if-else')
    expect(page.text()).not.toContain('student-practice')
    expect(page.text()).not.toContain('teacher-assignment')
    expect(page.find('.project-link').attributes('href')).toBe('/projects/teacher-if-else')
    await page.findAll('button').find(item => item.text() === '打开 →')!.trigger('click')
    expect(mocks.push).toHaveBeenCalledWith('/projects/teacher-if-else')
    page.unmount()
  })

  it('creates a project without requiring a class and keeps an entry after returning', async () => {
    mocks.prompt.mockResolvedValue({ value: '  我的 if-else 演示  ' })
    mocks.api.mockResolvedValue(project('new-practice'))
    const page = await open()
    await page.findAll('button').find(item => item.text() === '＋ 新建教师练习')!.trigger('click'); await flushPromises()
    expect(mocks.api).toHaveBeenCalledWith('/projects', { method: 'POST', body: { name: '我的 if-else 演示' } })
    expect(mocks.push).toHaveBeenCalledWith('/projects/new-practice')
    expect(page.findAll('.practice-row')).toHaveLength(2)
    page.unmount()
    mocks.apiList.mockResolvedValue([project('new-practice')])
    const reopened = await open()
    expect(reopened.find('.project-link').attributes('href')).toBe('/projects/new-practice')
    reopened.unmount()
  })
})
