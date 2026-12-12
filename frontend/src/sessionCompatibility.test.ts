import { afterEach, expect, it, vi } from 'vitest'

vi.mock('./composables/draftCache', () => ({ clearUserDrafts: vi.fn() }))
afterEach(() => { vi.unstubAllGlobals() })
it('loads and signs out when the browser rejects BroadcastChannel creation', async () => {
  vi.stubGlobal('BroadcastChannel', class { constructor() { throw new DOMException('Blocked', 'SecurityError') } })
  const user = { id: 'student', username: 'student', name: '学生', role: 'student', must_change_password: false }
  const fetch = vi.fn().mockResolvedValueOnce(new Response(JSON.stringify(user), { status: 200 })).mockResolvedValueOnce(new Response(null, { status: 204 }))
  vi.stubGlobal('fetch', fetch)
  const { session, login, logout } = await import('./session')
  await login('student', 'only-a-unit-test')
  expect(session.user?.id).toBe('student')
  await logout()
  expect(session.user).toBeNull()
})
