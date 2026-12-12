import { reactive } from 'vue'
import { api } from './api/client'
import type { User } from './api/types'
import { clearUserDrafts } from './composables/draftCache'

export const session = reactive({ user: null as User | null, loading: false, loaded: false })
const identityKey = 'codeclassroom-session-identity'
const sessionChannel = (() => { try { return typeof BroadcastChannel !== 'undefined' ? new BroadcastChannel('codeclassroom-session') : null } catch { return null } })()
let identityGeneration = 0
function remember(user: User | null) {
  try { if (user) sessionStorage.setItem(identityKey, JSON.stringify(user)); else sessionStorage.removeItem(identityKey) } catch { /* Private browsing may disable storage. */ }
}
function offlineIdentity(): User | null {
  try {
    const user = JSON.parse(sessionStorage.getItem(identityKey) || 'null') as User | null
    return user && typeof user.id === 'string' && typeof user.username === 'string' && ['student', 'teacher'].includes(user.role) ? user : null
  } catch { return null }
}
let pending: Promise<User | null> | null = null
export async function loadSession(force = false): Promise<User | null> {
  if (session.loaded && !force) return session.user
  if (pending) return pending
  session.loading = true
  const generation = identityGeneration
  pending = api<User>('/auth/me').then(user => {
    if (generation !== identityGeneration) return session.user
    session.user = user; remember(user); return user
  }).catch(error => {
    if (generation !== identityGeneration) return session.user
    // A cached identity only opens the local recovery view; the API still authorizes every request.
    if (error.status === 0) { const identity = offlineIdentity(); if (identity) { session.user = identity; return identity } }
    session.user = null
    if (error.status !== 401) throw error
    remember(null)
    if (force) window.dispatchEvent(new CustomEvent('classroom:unauthorized'))
    return null
  }).finally(() => { session.loading = false; session.loaded = true; pending = null })
  return pending
}
export async function login(username: string, password: string) {
  identityGeneration++
  const user = await api<User>('/auth/login', { method: 'POST', body: { username, password } })
  session.user = user; session.loaded = true; remember(user)
  return user
}
function clearTeacherEdits(userId?: string) {
  if (!userId) return
  try {
    for (const key of Object.keys(sessionStorage)) {
      if (key.startsWith(`assignment:${userId}:`)) sessionStorage.removeItem(key)
    }
  } catch { /* Private browsing may disable storage. */ }
}
export async function logout() {
  const userId = session.user?.id
  await api<void>('/auth/logout', { method: 'POST' })
  identityGeneration++
  clearTeacherEdits(userId)
  try { sessionChannel?.postMessage({ type: 'explicit-logout', userId }) } catch { /* Server logout still revokes the session when browser tab messaging is unavailable. */ }
  session.user = null; session.loaded = true; remember(null)
}
export async function changePassword(current_password: string, new_password: string) {
  await api<void>('/auth/password', { method: 'POST', body: { current_password, new_password } })
  clearTeacherEdits(session.user?.id)
  identityGeneration++
  session.user = null; session.loaded = true; remember(null)
}
window.addEventListener('classroom:unauthorized', () => { identityGeneration++; session.user = null; session.loaded = true; remember(null) })
window.addEventListener('online', () => { void loadSession(true).catch(() => undefined) })
if (sessionChannel) sessionChannel.onmessage = async (event: MessageEvent) => {
  const message = event.data
  if (message?.type !== 'explicit-logout' || typeof message.userId !== 'string' || (session.user?.id || offlineIdentity()?.id) !== message.userId) return
  identityGeneration++; session.user = null; session.loaded = true; remember(null)
  clearTeacherEdits(message.userId)
  const detail = { waitUntil: [] as Promise<void>[] }
  window.dispatchEvent(new CustomEvent('classroom:explicit-logout', { detail }))
  try { await Promise.all(detail.waitUntil); await clearUserDrafts(message.userId) }
  finally { window.dispatchEvent(new CustomEvent('classroom:unauthorized')) }
}
