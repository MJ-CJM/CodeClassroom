import 'fake-indexeddb/auto';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { clearUserDrafts, findDraft, writeDraft, type CachedDraft } from './draftCache';

function record(userId: string, tabId: string, updatedAt: number): CachedDraft {
  return { key: `${userId}:project:${tabId}`, userId, projectId: 'project', tabId, updatedAt,
    base: { project: { id: 'project', owner_id: userId, assignment_id: null, name: 'local', source_root: 'src', main_class: 'Main', revision: 1 }, nodes: [], read_only: false },
    operations: [{ seq: 1, operation: { op: 'create', id: 'file', parent_id: null, name: 'note.txt', kind: 'file', content: userId } }], pendingSave: null, pendingAction: null, nextSeq: 2 };
}
describe('device drafts', () => {
  it('isolates accounts and tabs and clears only the explicitly logged-out account', async () => {
    await writeDraft(record('alice', 'tab-one', 1)); await writeDraft(record('alice', 'tab-two', 2)); await writeDraft(record('bob', 'tab-one', 3));
    expect((await findDraft('alice', 'project', 'tab-one'))?.tabId).toBe('tab-one');
    expect((await findDraft('alice', 'project', 'new-tab'))?.tabId).toBe('tab-two');
    await clearUserDrafts('alice');
    expect(await findDraft('alice', 'project', 'tab-one')).toBeUndefined(); expect((await findDraft('bob', 'project', 'tab-one'))?.userId).toBe('bob');
  });
});

describe('workspace tab identity', () => {
  afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.useRealTimers(); });
  it('still opens server projects when browser session storage is blocked', async () => {
    vi.resetModules(); vi.stubGlobal('BroadcastChannel', undefined);
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new DOMException('Blocked', 'SecurityError'); });
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new DOMException('Blocked', 'SecurityError'); });
    const { currentTabId } = await import('./draftCache');
    const id = await currentTabId();
    expect(id).toMatch(/^[0-9a-f-]{36}$/);
    expect(await currentTabId()).toBe(id);
  });
  it('falls back to this page identity when tab coordination is unavailable', async () => {
    vi.resetModules();
    vi.stubGlobal('BroadcastChannel', class { constructor() { throw new DOMException('Blocked', 'SecurityError'); } });
    const { currentTabId } = await import('./draftCache');
    expect(await currentTabId()).toBeTruthy();
  });
  it('bounds a hanging IndexedDB open and closes a connection that arrives after timeout', async () => {
    vi.resetModules(); vi.useFakeTimers();
    const request: { onsuccess?: () => void; result: { close: ReturnType<typeof vi.fn> } } = { result: { close: vi.fn() } };
    vi.stubGlobal('indexedDB', { open: () => request });
    const { findDraft } = await import('./draftCache');
    const rejected = expect(findDraft('alice', 'project', 'tab')).rejects.toThrow('读取本机草稿超时');
    await vi.advanceTimersByTimeAsync(1500); await rejected;
    request.onsuccess!();
    expect(request.result.close).toHaveBeenCalledOnce();
  });
  it('bounds a hanging IndexedDB transaction and aborts it without deleting stored drafts', async () => {
    vi.resetModules(); vi.useFakeTimers();
    const tx = { objectStore: () => ({ getAll: () => ({}) }), abort: vi.fn() };
    const db = { transaction: () => tx, close: vi.fn() };
    const request: { onsuccess?: () => void; result: typeof db } = { result: db };
    vi.stubGlobal('indexedDB', { open: () => { queueMicrotask(() => request.onsuccess!()); return request; } });
    const { findDraft } = await import('./draftCache');
    const rejected = expect(findDraft('alice', 'project', 'tab')).rejects.toThrow('访问本机草稿超时');
    await vi.advanceTimersByTimeAsync(1500); await rejected;
    expect(tx.abort).toHaveBeenCalledOnce();
    expect(db.close).toHaveBeenCalledOnce();
  });
});
