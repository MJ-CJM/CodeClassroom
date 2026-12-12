import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { User } from './api/types'

const clearDrafts = vi.hoisted(() => vi.fn(async () => undefined))
vi.mock('./composables/draftCache', () => ({ clearUserDrafts: clearDrafts }))
class TestChannel {
  static instances: TestChannel[] = []
  onmessage: ((event: MessageEvent) => Promise<void>) | null = null
  postMessage = vi.fn()
  constructor() { TestChannel.instances.push(this) }
}
vi.stubGlobal('BroadcastChannel', TestChannel)
const { session, login, loadSession, logout } = await import('./session')
const user: User = { id: 'student-1', username: 'student1', name: '学生一', role: 'student', must_change_password: false }
const fetchMock = vi.fn()
function response(body: unknown, status = 200) { return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }) }
async function signedIn() { fetchMock.mockResolvedValueOnce(response(user)); await login(user.username, 'password123') }

beforeEach(() => {
  session.user = null; session.loaded = false; session.loading = false
  sessionStorage.clear(); fetchMock.mockReset(); clearDrafts.mockClear()
  TestChannel.instances[0]!.postMessage.mockClear()
  vi.stubGlobal('fetch', fetchMock)
})

describe('session expiry, offline recovery and shared-computer logout', () => {
  it('uses only a previously known identity after a network failure to reopen local recovery', async () => {
    await signedIn()
    fetchMock.mockRejectedValueOnce(new TypeError('offline'))
    expect(await loadSession(true)).toEqual(user)
    expect(clearDrafts).not.toHaveBeenCalled()
  })
  it('never falls back to a cached identity after a server 401 and preserves unsynchronized drafts', async () => {
    await signedIn()
    fetchMock.mockResolvedValueOnce(response({ detail: 'expired' }, 401))
    expect(await loadSession(true)).toBeNull()
    expect(session.user).toBeNull()
    expect(sessionStorage.getItem('codeclassroom-session-identity')).toBeNull()
    expect(clearDrafts).not.toHaveBeenCalled()
  })
  it('does not broadcast or clear the active identity when explicit logout fails', async () => {
    await signedIn()
    fetchMock.mockRejectedValueOnce(new TypeError('offline'))
    await expect(logout()).rejects.toThrow('无法连接服务器')
    expect(session.user?.id).toBe(user.id)
    expect(TestChannel.instances[0]!.postMessage).not.toHaveBeenCalled()
    expect(clearDrafts).not.toHaveBeenCalled()
  })
  it('removes only the signed-out account’s assignment drafts even outside the teacher view', async () => {
    await signedIn()
    const key = `assignment:${user.id}:class:assignment:edit`
    sessionStorage.setItem(key, 'tests')
    sessionStorage.setItem('assignment:other:class:assignment:edit', 'other')
    fetchMock.mockResolvedValueOnce(new Response(null, { status: 204 }))
    await logout()
    expect(sessionStorage.getItem(key)).toBeNull()
    expect(sessionStorage.getItem('assignment:other:class:assignment:edit')).toBe('other')
  })
  it('does not resurrect a logged-out identity when an earlier verification response arrives late', async () => {
    await signedIn()
    let finishVerification!: (response: Response) => void
    fetchMock.mockReturnValueOnce(new Promise<Response>(resolve => { finishVerification = resolve }))
    const verification = loadSession(true)
    fetchMock.mockResolvedValueOnce(new Response(null, { status: 204 }))
    await logout()
    finishVerification(response(user)); await verification
    expect(session.user).toBeNull()
    expect(sessionStorage.getItem('codeclassroom-session-identity')).toBeNull()
  })
  it('flushes other tabs before clearing account drafts on a matching explicit logout broadcast', async () => {
    await signedIn()
    let finishFlush!: () => void
    const flush = new Promise<void>(resolve => { finishFlush = resolve })
    const listener = (event: Event) => { (event as CustomEvent<{ waitUntil: Promise<void>[] }>).detail.waitUntil.push(flush) }
    window.addEventListener('classroom:explicit-logout', listener)
    const message = TestChannel.instances[0]!.onmessage!(new MessageEvent('message', { data: { type: 'explicit-logout', userId: user.id } }))
    expect(clearDrafts).not.toHaveBeenCalled()
    finishFlush(); await message
    expect(clearDrafts).toHaveBeenCalledWith(user.id)
    expect(session.user).toBeNull()
    window.removeEventListener('classroom:explicit-logout', listener)
  })
})
