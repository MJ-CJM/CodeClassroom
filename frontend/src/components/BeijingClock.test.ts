import { mount } from '@vue/test-utils'
import { afterEach, expect, it, vi } from 'vitest'
import BeijingClock from './BeijingClock.vue'

afterEach(() => {
  vi.restoreAllMocks()
  vi.useRealTimers()
})

it('shows Beijing time and rolls over at midnight on the next second', async () => {
  vi.useFakeTimers()
  vi.setSystemTime(new Date('2026-12-31T15:59:59.900Z'))
  const wrapper = mount(BeijingClock)
  expect(wrapper.text()).toContain('北京时间')
  expect(wrapper.get('time').text()).toBe('2026-12-31 23:59:59')
  await vi.advanceTimersByTimeAsync(100)
  expect(wrapper.get('time').text()).toBe('2027-01-01 00:00:00')
  expect(wrapper.get('time').attributes('datetime')).toBe('2027-01-01T00:00:00+08:00')
  wrapper.unmount()
  expect(vi.getTimerCount()).toBe(0)
})

it('pauses in a hidden tab and reads the current time immediately on return', async () => {
  vi.useFakeTimers()
  vi.setSystemTime(new Date('2026-07-04T04:15:07Z'))
  const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(false)
  const wrapper = mount(BeijingClock)
  hidden.mockReturnValue(true)
  document.dispatchEvent(new Event('visibilitychange'))
  expect(vi.getTimerCount()).toBe(0)
  vi.setSystemTime(new Date('2026-07-04T09:05:00Z'))
  hidden.mockReturnValue(false)
  document.dispatchEvent(new Event('visibilitychange'))
  await wrapper.vm.$nextTick()
  expect(wrapper.get('time').text()).toBe('2026-07-04 17:05:00')
  wrapper.unmount()
})
