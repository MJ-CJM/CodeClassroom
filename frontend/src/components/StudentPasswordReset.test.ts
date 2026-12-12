import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { User } from '../api/types'

const mocks = vi.hoisted(() => ({ api: vi.fn(), confirm: vi.fn(), copy: vi.fn() }))
vi.mock('../api/client', async original => ({ ...await original<typeof import('../api/client')>(), api: mocks.api }))
vi.mock('element-plus', () => ({ ElMessage: { success: vi.fn(), error: vi.fn(), warning: vi.fn() }, ElMessageBox: { confirm: mocks.confirm } }))
import StudentPasswordReset from './StudentPasswordReset.vue'
const student: User = { id: 'student-id', username: 'student001', name: '学生一', role: 'student', must_change_password: false }
const button = { emits: ['click'], template: '<button @click="$emit(\'click\')"><slot /></button>' }
const stubs = { ElButton: button, ElDialog: { props: ['modelValue'], template: '<div v-if="modelValue"><slot /><slot name="footer" /></div>' } }
beforeEach(() => {
  mocks.api.mockReset(); mocks.confirm.mockReset(); mocks.copy.mockReset()
  mocks.confirm.mockResolvedValue(undefined)
  mocks.api.mockResolvedValue({ username: 'student001', temporary_password: 'unit-test-temporary', must_change_password: true })
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: mocks.copy } })
})
function open() { return mount(StudentPasswordReset, { props: { classId: 'class-id', student }, global: { stubs } }) }

describe('teacher student password rescue', () => {
  it('requires confirmation of the exact account and forgets the temporary password on close', async () => {
    const page = open()
    await page.find('button').trigger('click'); await flushPromises()
    expect(mocks.confirm).toHaveBeenCalledWith(expect.stringContaining('学生一（student001）'), '重置学生密码', expect.any(Object))
    expect(mocks.api).toHaveBeenCalledWith('/classes/class-id/students/student-id/reset-password', { method: 'POST' })
    expect(page.text()).toContain('unit-test-temporary')
    await page.findAll('button').find(item => item.text() === '复制临时密码')!.trigger('click')
    expect(mocks.copy).toHaveBeenCalledWith('unit-test-temporary')
    await page.findAll('button').find(item => item.text() === '已记录，关闭')!.trigger('click'); await flushPromises()
    expect(page.text()).not.toContain('unit-test-temporary')
    page.unmount()
  })
  it('does not reset when the teacher cancels', async () => {
    mocks.confirm.mockRejectedValue('cancel')
    const page = open(); await page.find('button').trigger('click'); await flushPromises()
    expect(mocks.api).not.toHaveBeenCalled(); page.unmount()
  })
  it('does not reveal a result for a student after the selected class changes', async () => {
    let finish!: (value: unknown) => void
    mocks.api.mockReturnValue(new Promise(resolve => { finish = resolve }))
    const page = open(); await page.find('button').trigger('click'); await flushPromises()
    await page.setProps({ classId: 'another-class' })
    finish({ username: 'student001', temporary_password: 'discard-this-result', must_change_password: true }); await flushPromises()
    expect(page.text()).not.toContain('discard-this-result'); page.unmount()
  })
})
