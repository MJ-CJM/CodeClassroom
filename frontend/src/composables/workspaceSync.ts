import type { CachedDraft, PendingAction, PendingSave, QueuedOperation } from './draftCache';
import { applyOperations, type Operation, type WorkspaceData } from './workspaceTypes';

export interface SyncTransport {
  save(body: PendingSave): Promise<WorkspaceData>;
  fetch(): Promise<WorkspaceData>;
  action(kind: 'run' | 'submit', body: { expected_revision: number; idempotency_key: string; stdin?: string }): Promise<unknown>;
}
export interface SyncCache { write(draft: CachedDraft): Promise<void>; remove(key: string): Promise<void> }
export function errorMessage(error: unknown): string { return error instanceof Error ? error.message : '请求失败，请重试'; }
function statusOf(error: unknown): number | undefined { return (error as { status?: number })?.status; }

/** One ordered stream per browser tab. An action fences the stream at the click's sequence. */
export class WorkspaceSync {
  base: WorkspaceData;
  current: WorkspaceData;
  operations: QueuedOperation[] = [];
  pendingSave: PendingSave | null = null;
  pendingAction: PendingAction | null = null;
  nextSeq = 1;
  saving = false;
  acting = false;
  conflict: WorkspaceData | null = null;
  error = '';
  cacheError = '';
  cachePending = 0;
  recovered = false;
  private serial: Promise<unknown> = Promise.resolve();
  private cacheSerial: Promise<unknown> = Promise.resolve();
  private timer: ReturnType<typeof setTimeout> | undefined;
  private disposed = false;
  private generation = 0;
  private repairOnNextSave = false;
  readonly key: string;

  constructor(
    readonly userId: string, readonly projectId: string, readonly tabId: string,
    data: WorkspaceData, readonly transport: SyncTransport, readonly cache: SyncCache,
    readonly changed: () => void = () => {},
  ) { this.base = data; this.current = data; this.key = `${userId}:${projectId}:${tabId}`; }

  get dirty(): boolean { return this.operations.length > 0 || this.pendingSave !== null; }
  get needsAttention(): boolean { return this.dirty || this.pendingAction !== null; }

  restore(draft: CachedDraft): void {
    if (this.current.read_only || draft.userId !== this.userId || draft.projectId !== this.projectId) return;
    const remote = this.base;
    this.base = draft.base; this.operations = draft.operations; this.pendingSave = draft.pendingSave;
    this.pendingAction = draft.pendingAction; this.nextSeq = draft.nextSeq;
    this.current = applyOperations(this.base, this.operations.map(q => q.operation)); this.recovered = true;
    // A pending mutation may already have committed: retry its same key before declaring conflict.
    if (remote.project.revision !== this.base.project.revision && !this.pendingSave && this.pendingAction?.expected_revision === undefined) this.conflict = remote;
    this.changed();
  }

  edit(operations: Operation[]): void {
    if (this.current.read_only || this.disposed) return;
    this.current = applyOperations(this.current, operations);
    this.operations.push(...operations.map(operation => ({ seq: this.nextSeq++, operation })));
    this.error = ''; void this.persist().catch(() => {}); this.changed(); this.schedule();
  }

  schedule(): void {
    if (this.timer) clearTimeout(this.timer);
    if (this.disposed || this.pendingAction || this.conflict || !this.dirty) return;
    this.timer = setTimeout(() => { void this.save().catch(() => {}); }, 1000);
  }

  private record(): CachedDraft {
    return JSON.parse(JSON.stringify({ key: this.key, userId: this.userId, projectId: this.projectId,
      tabId: this.tabId, updatedAt: Date.now(), base: this.base, operations: this.operations,
      pendingSave: this.pendingSave, pendingAction: this.pendingAction, nextSeq: this.nextSeq }));
  }

  async persist(): Promise<void> {
    const record = this.record(); const dirty = this.needsAttention;
    this.cachePending++; this.changed();
    const work = this.cacheSerial.catch(() => {}).then(() => this.disposed ? undefined : dirty ? this.cache.write(record) : this.cache.remove(this.key));
    this.cacheSerial = work;
    try { await work; this.cacheError = ''; }
    catch (error) { this.cacheError = `本机备份失败：${errorMessage(error)}。请保持页面打开并导出本地副本。`; throw error; }
    finally { this.cachePending--; this.changed(); }
  }

  save(): Promise<void> {
    if (this.pendingAction) return Promise.reject(new Error('请先完成或取消待确认的运行／提交请求'));
    const boundary = this.nextSeq - 1;
    return this.enqueue(() => this.saveThrough(boundary));
  }

  private enqueue<T>(task: () => Promise<T>): Promise<T> {
    const work = this.serial.catch(() => {}).then(task); this.serial = work; return work;
  }

  private async saveThrough(boundary: number): Promise<void> {
    if (this.conflict) throw new Error('存在版本冲突，请先处理本地和服务器副本');
    const generation = this.generation;
    while (this.pendingSave || this.operations.some(q => q.seq <= boundary)) {
      if (!this.pendingSave) {
        const queue = this.operations.filter(q => q.seq <= boundary);
        const operations = this.repairOnNextSave ? replacementOperations(this.base, applyOperations(this.base, queue.map(q => q.operation))) : compactOperations(queue.map(q => q.operation));
        this.pendingSave = { expected_revision: this.base.project.revision, operations,
          mutation_id: crypto.randomUUID(), through: queue[queue.length - 1]!.seq };
      }
      const batch = this.pendingSave;
      this.saving = true; this.error = ''; this.changed();
      // A failed local backup should not prevent a still-online server save.
      await this.persist().catch(() => {});
      try {
        const result = await this.transport.save(batch);
        if (this.disposed || generation !== this.generation) return;
        this.base = result; this.operations = this.operations.filter(q => q.seq > batch.through);
        this.repairOnNextSave = false;
        this.pendingSave = null; this.current = applyOperations(result, this.operations.map(q => q.operation));
        await this.persist().catch(() => {});
      } catch (error) {
        this.error = errorMessage(error);
        if (statusOf(error) === 422 || statusOf(error) === 400) {
          // A definite validation rejection is safe to rebuild from the corrected final tree.
          this.pendingSave = null; this.repairOnNextSave = true; await this.persist().catch(() => {});
        }
        if (statusOf(error) === 409) {
          try { this.conflict = await this.transport.fetch(); } catch { this.error += '；读取服务器副本失败，请联网后重试。'; }
        }
        throw error;
      } finally { this.saving = false; this.changed(); }
    }
  }

  action<T>(kind: 'run' | 'submit', stdin = ''): Promise<T> {
    if (this.acting) return Promise.reject(new Error('请求正在受理，请稍候'));
    if (this.pendingAction && this.pendingAction.kind !== kind) return Promise.reject(new Error('请先确认上一次请求的结果'));
    if (!this.pendingAction) this.pendingAction = { kind, boundary: this.nextSeq - 1, idempotency_key: crypto.randomUUID(), stdin };
    this.acting = true; if (this.timer) clearTimeout(this.timer); this.changed();
    return this.enqueue(async () => {
      const action = this.pendingAction!;
      try {
        await this.persist();
        if (action.expected_revision === undefined) {
          await this.saveThrough(action.boundary);
          action.expected_revision = this.base.project.revision;
          await this.persist();
        }
        const result = await this.transport.action(kind, {
          expected_revision: action.expected_revision, idempotency_key: action.idempotency_key,
          ...(kind === 'run' ? { stdin: action.stdin } : {}),
        });
        this.pendingAction = null; this.error = ''; await this.persist().catch(() => {}); return result as T;
      } catch (error) {
        this.error = errorMessage(error);
        const status = statusOf(error);
        if (status && status >= 400 && status < 500 && status !== 401 && status !== 408) {
          // A definitive rejection did not create a run/submission; uncertain network failures retain the key.
          this.pendingAction = null;
          if (status === 409) try { this.conflict = await this.transport.fetch(); } catch { /* keep local data */ }
          await this.persist().catch(() => {});
        }
        throw error;
      } finally { this.acting = false; this.changed(); this.schedule(); }
    });
  }

  async discardPendingAction(): Promise<void> {
    if (this.acting) return;
    this.pendingAction = null; await this.persist(); this.changed(); this.schedule();
  }

  /** Explicit conflict choice only. IDs are regenerated to avoid reusing server-deleted entities. */
  async resolveConflict(choice: 'server' | 'local'): Promise<void> {
    if (!this.conflict || this.saving || this.acting) return;
    const desired = this.current; const server = this.conflict;
    this.generation++; this.base = server; this.current = server; this.operations = [];
    this.pendingSave = null; this.pendingAction = null; this.conflict = null; this.error = '';
    if (choice === 'local') {
      const ops: Operation[] = server.nodes.filter(n => !n.parent_id).map(n => ({ op: 'delete', id: n.id }));
      const ids = new Map(desired.nodes.map(n => [n.id, crypto.randomUUID()]));
      const remaining = [...desired.nodes]; const emitted = new Set<string>();
      while (remaining.length) {
        const index = remaining.findIndex(n => !n.parent_id || emitted.has(n.parent_id));
        if (index < 0) throw new Error('本地文件树损坏，请先导出副本');
        const node = remaining.splice(index, 1)[0]!; emitted.add(node.id);
        ops.push({ op: 'create', id: ids.get(node.id)!, parent_id: node.parent_id ? ids.get(node.parent_id)! : null,
          name: node.name, kind: node.kind, ...(node.kind === 'file' ? { content: node.content ?? '' } : {}) });
      }
      ops.push({ op: 'configure', source_root: desired.project.source_root, main_class: desired.project.main_class });
      this.edit(ops);
    }
    await this.persist(); this.changed(); this.schedule();
  }

  dispose(): void { this.disposed = true; if (this.timer) clearTimeout(this.timer); }
  async disposeAndFlush(): Promise<void> { this.dispose(); await this.cacheSerial.catch(() => {}); }
}

/** Keystrokes while offline must not exhaust the server's operation-count limit. */
export function compactOperations(operations: Operation[]): Operation[] {
  const latestUpdate = new Map<string, number>(); let latestConfiguration = -1;
  operations.forEach((operation, index) => {
    if (operation.op === 'update') latestUpdate.set(operation.id, index);
    if (operation.op === 'configure') latestConfiguration = index;
  });
  return operations.filter((operation, index) =>
    operation.op === 'update' ? latestUpdate.get(operation.id) === index :
      operation.op === 'configure' ? latestConfiguration === index : true);
}

export function replacementOperations(base: WorkspaceData, desired: WorkspaceData): Operation[] {
  const result: Operation[] = base.nodes.filter(n => !n.parent_id).map(n => ({ op: 'delete', id: n.id }));
  const remaining = [...desired.nodes]; const emitted = new Set<string>();
  while (remaining.length) {
    const index = remaining.findIndex(n => !n.parent_id || emitted.has(n.parent_id));
    if (index < 0) throw new Error('本地文件树损坏，请先导出副本');
    const node = remaining.splice(index, 1)[0]!; emitted.add(node.id);
    result.push({ op: 'create', id: node.id, parent_id: node.parent_id, name: node.name, kind: node.kind,
      ...(node.kind === 'file' ? { content: node.content ?? '' } : {}) });
  }
  result.push({ op: 'configure', source_root: desired.project.source_root, main_class: desired.project.main_class });
  return result;
}
