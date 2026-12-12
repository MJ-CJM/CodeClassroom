import type { Operation, WorkspaceData } from './workspaceTypes';

export interface QueuedOperation { seq: number; operation: Operation }
export interface PendingSave {
  expected_revision: number; operations: Operation[]; mutation_id: string; through: number;
}
export interface PendingAction {
  kind: 'run' | 'submit'; boundary: number; idempotency_key: string; stdin: string;
  expected_revision?: number;
}
export interface CachedDraft {
  key: string; userId: string; projectId: string; tabId: string; updatedAt: number;
  base: WorkspaceData; operations: QueuedOperation[]; pendingSave: PendingSave | null;
  pendingAction: PendingAction | null; nextSeq: number;
}

const databaseName = 'codex-classroom-drafts';
const storeName = 'drafts';
const storageTimeoutMs = 1500;
function database(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(databaseName, 1);
    let settled = false;
    const fail = (error: unknown) => { if (settled) return; settled = true; clearTimeout(timer); reject(error); };
    const timer = setTimeout(() => fail(new Error('读取本机草稿超时，请检查浏览器存储权限后重试')), storageTimeoutMs);
    request.onupgradeneeded = () => {
      if (!request.result.objectStoreNames.contains(storeName)) request.result.createObjectStore(storeName, { keyPath: 'key' });
    };
    request.onsuccess = () => { if (settled) { request.result.close(); return; } settled = true; clearTimeout(timer); resolve(request.result); };
    request.onerror = () => fail(request.error);
    request.onblocked = () => fail(new Error('本机草稿存储被其他页面占用，请关闭旧页面后重试'));
  });
}

async function transaction<T>(mode: IDBTransactionMode, action: (store: IDBObjectStore) => IDBRequest<T>): Promise<T> {
  const db = await database();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(storeName, mode); const request = action(tx.objectStore(storeName));
    let settled = false;
    const fail = (error: unknown) => { if (settled) return; settled = true; clearTimeout(timer); db.close(); reject(error); };
    const timer = setTimeout(() => { fail(new Error('访问本机草稿超时，请检查浏览器存储权限后重试')); try { tx.abort(); } catch { /* Transaction may already be closed. */ } }, storageTimeoutMs);
    tx.oncomplete = () => { if (settled) return; settled = true; clearTimeout(timer); db.close(); resolve(request.result); };
    tx.onerror = () => fail(tx.error || request.error);
    tx.onabort = () => fail(tx.error || new Error('本机草稿保存被中止'));
  });
}
export async function writeDraft(draft: CachedDraft): Promise<void> {
  await transaction('readwrite', store => store.put(JSON.parse(JSON.stringify(draft))));
}
export async function removeDraft(key: string): Promise<void> { await transaction('readwrite', store => store.delete(key)); }
export async function findDraft(userId: string, projectId: string, tabId: string): Promise<CachedDraft | undefined> {
  const records = await transaction<CachedDraft[]>('readonly', store => store.getAll());
  const matching = records.filter(d => d.userId === userId && d.projectId === projectId);
  return matching.find(d => d.tabId === tabId) ?? matching.sort((a, b) => b.updatedAt - a.updatedAt)[0];
}
export async function clearUserDrafts(userId: string): Promise<void> {
  const records = await transaction<CachedDraft[]>('readonly', store => store.getAll());
  await Promise.all(records.filter(d => d.userId === userId).map(d => removeDraft(d.key)));
}
let tabIdentity: Promise<string> | undefined;
export function currentTabId(): Promise<string> {
  if (tabIdentity) return tabIdentity;
  tabIdentity = new Promise(resolve => {
    const key = 'codeclassroom-tab-id';
    let value: string = crypto.randomUUID();
    try { value = sessionStorage.getItem(key) || value; } catch { /* Storage can be unavailable even while the server is reachable. */ }
    const finish = () => { try { sessionStorage.setItem(key, value); } catch { /* Retain this page's in-memory identity. */ } resolve(value); };
    if (typeof BroadcastChannel === 'undefined') { finish(); return; }
    const instance = crypto.randomUUID(); let settled = false;
    // Duplicating a browser tab copies sessionStorage. Claim its ID before writing any draft.
    let channel: BroadcastChannel;
    try { channel = new BroadcastChannel('codeclassroom-draft-tabs'); }
    catch { finish(); return; }
    channel.onmessage = event => {
      const message = event.data as { type?: string; id?: string; instance?: string; to?: string };
      if (message.type === 'probe' && message.id === value && message.instance !== instance &&
          (settled || instance < (message.instance ?? ''))) {
        channel.postMessage({ type: 'claimed', id: value, to: message.instance });
      }
      if (!settled && message.type === 'claimed' && message.id === value && message.to === instance) value = crypto.randomUUID();
    };
    try { channel.postMessage({ type: 'probe', id: value, instance }); }
    catch { channel.close(); finish(); return; }
    setTimeout(() => { settled = true; finish(); }, 60);
    window.addEventListener('pagehide', () => channel.close(), { once: true });
  });
  return tabIdentity;
}
