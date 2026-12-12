import { afterEach, describe, expect, it, vi } from 'vitest';
import { WorkspaceSync, type SyncCache, type SyncTransport } from './workspaceSync';
import type { CachedDraft } from './draftCache';
import { applyOperations, parseDiagnostics, type WorkspaceData } from './workspaceTypes';

const initial = (): WorkspaceData => ({ project: { id: 'project-a', owner_id: 'student-a', assignment_id: 'assignment-a', name: 'Java', revision: 0, source_root: 'src', main_class: 'Main' }, read_only: false,
  nodes: [{ id: 'dir', project_id: 'project-a', parent_id: null, name: 'src', kind: 'directory', content: null }, { id: 'main', project_id: 'project-a', parent_id: 'dir', name: 'Main.java', kind: 'file', content: 'original' }] });
const clone = <T>(value: T): T => JSON.parse(JSON.stringify(value));
function deferred<T>() { let resolve!: (value: T) => void; const promise = new Promise<T>(r => { resolve = r; }); return { promise, resolve }; }
const created: WorkspaceSync[] = [];
function setup() {
  let server = initial(); let stored: CachedDraft | undefined;
  const accepted = new Map<string, WorkspaceData>();
  const cache: SyncCache = { write: vi.fn(async record => { stored = clone(record); }), remove: vi.fn(async () => { stored = undefined; }) };
  const transport: SyncTransport = {
    fetch: vi.fn(async () => clone(server)),
    save: vi.fn(async body => {
      if (accepted.has(body.mutation_id)) return clone(accepted.get(body.mutation_id)!);
      if (body.expected_revision !== server.project.revision) throw Object.assign(new Error('conflict'), { status: 409 });
      server = applyOperations(server, body.operations); server.project.revision++; accepted.set(body.mutation_id, clone(server)); return clone(server);
    }),
    action: vi.fn(async (_kind, body) => ({ id: 'accepted', revision: body.expected_revision, source: server.nodes.find(n => n.id === 'main')?.content })),
  };
  const sync = new WorkspaceSync('student-a', 'project-a', 'tab-one', initial(), transport, cache); created.push(sync);
  return { sync, transport, cache, get stored() { return stored; }, get server() { return server; }, setServer(value: WorkspaceData) { server = clone(value); } };
}
afterEach(() => { created.splice(0).forEach(sync => sync.dispose()); vi.useRealTimers(); });

describe('workspace ordered persistence', () => {
  it('fences a click during an in-flight save and keeps later typing out of the run', async () => {
    const setupData = setup(); const { sync, transport } = setupData; const entered = deferred<void>(); const release = deferred<void>();
    const save = transport.save;
    transport.save = vi.fn(async body => { entered.resolve(); await release.promise; return save(body); });
    sync.edit([{ op: 'update', id: 'main', content: 'clicked version' }]);
    const saving = sync.save(); await entered.promise;
    const action = sync.action<{ source: string; revision: number }>('run', 'input at click');
    sync.edit([{ op: 'update', id: 'main', content: 'typed after click' }]);
    release.resolve(); await saving;
    const result = await action;
    expect(result.source).toBe('clicked version'); expect(result.revision).toBe(1);
    expect(sync.current.nodes.find(n => n.id === 'main')?.content).toBe('typed after click'); expect(sync.dirty).toBe(true);
    await sync.save(); expect(setupData.server.nodes.find(n => n.id === 'main')?.content).toBe('typed after click');
  });

  it('retries a lost save response with the identical mutation and survives reload after commit', async () => {
    const context = setup(); const { sync, transport, cache } = context; const realSave = transport.save; let first = true;
    transport.save = vi.fn(async body => { const result = await realSave(body); if (first) { first = false; throw Object.assign(new Error('response lost'), { status: 0 }); } return result; });
    sync.edit([{ op: 'update', id: 'main', content: 'saved once' }]);
    await expect(sync.save()).rejects.toThrow('response lost');
    const draft = clone(context.stored!); const firstRequest = clone(sync.pendingSave!);
    sync.dispose();
    const recovered = new WorkspaceSync('student-a', 'project-a', 'tab-one', context.server, transport, cache); created.push(recovered);
    recovered.restore(draft); expect(recovered.conflict).toBeNull();
    await recovered.save();
    expect(transport.save).toHaveBeenLastCalledWith(firstRequest); expect(recovered.base.project.revision).toBe(1); expect(recovered.dirty).toBe(false);
  });

  it('keeps the original submission key and revision after response loss, including subsequent edits', async () => {
    const { sync, transport } = setup(); let attempt = 0;
    transport.action = vi.fn(async () => { if (attempt++ === 0) throw Object.assign(new Error('unknown outcome'), { status: 0 }); return { id: 'same-submission' }; });
    sync.edit([{ op: 'update', id: 'main', content: 'submitted' }]);
    await expect(sync.action('submit')).rejects.toThrow('unknown outcome');
    const firstBody = clone(vi.mocked(transport.action).mock.calls[0]![1]);
    sync.edit([{ op: 'update', id: 'main', content: 'later draft' }]);
    await expect(sync.action('submit')).resolves.toEqual({ id: 'same-submission' });
    expect(vi.mocked(transport.action).mock.calls[1]![1]).toEqual(firstBody); expect(sync.dirty).toBe(true);
  });

  it('does not silently replace a newer server revision, and explicitly chosen local trees can be saved', async () => {
    const context = setup(); const { sync } = context;
    sync.edit([{ op: 'create', id: 'new-directory', parent_id: 'dir', name: 'demo', kind: 'directory' }, { op: 'move', id: 'main', parent_id: 'new-directory', name: 'Program.java' }, { op: 'configure', source_root: 'src', main_class: 'demo.Program' }]);
    const external = initial(); external.project.revision = 1; external.nodes[1]!.content = 'other tab'; context.setServer(external);
    await expect(sync.save()).rejects.toThrow('conflict');
    expect(sync.current.nodes.find(n => n.id === 'main')?.name).toBe('Program.java'); expect(sync.conflict?.nodes[1]?.content).toBe('other tab');
    await sync.resolveConflict('local'); await sync.save();
    expect(context.server.project.revision).toBe(2); expect(context.server.project.main_class).toBe('demo.Program');
    expect(context.server.nodes.some(n => n.name === 'Program.java')).toBe(true);
  });

  it('compacts thousands of offline keystrokes without losing tree or configuration operations', async () => {
    const { sync, transport } = setup();
    const operations = Array.from({ length: 1500 }, (_, index) => ({ op: 'update' as const, id: 'main', content: `edit ${index}` }));
    sync.edit([...operations, { op: 'create', id: 'empty', parent_id: 'dir', name: 'empty', kind: 'directory' }, { op: 'configure', source_root: 'src', main_class: 'Other' }]);
    await sync.save();
    const request = vi.mocked(transport.save).mock.calls[0]![0]; expect(request.operations).toHaveLength(3);
    expect(sync.current.nodes[1]?.content).toBe('edit 1499'); expect(sync.current.nodes.some(n => n.name === 'empty')).toBe(true);
  });

  it('allows correcting a validation-rejected edit instead of endlessly replaying its old payload', async () => {
    const { sync, transport } = setup(); const realSave = transport.save; let first = true;
    transport.save = vi.fn(async body => { if (first) { first = false; throw Object.assign(new Error('too large'), { status: 422 }); } return realSave(body); });
    sync.edit([{ op: 'update', id: 'main', content: 'too large' }]); await expect(sync.save()).rejects.toThrow('too large');
    sync.edit([{ op: 'update', id: 'main', content: 'fixed' }]); await sync.save();
    expect(sync.current.nodes.find(n => n.id === 'main')?.content).toBe('fixed'); expect(sync.dirty).toBe(false);
  });

  it('retains local tree, moved files and configuration for reload recovery', async () => {
    const context = setup(); const { sync, transport, cache } = context;
    sync.edit([{ op: 'create', id: 'empty', parent_id: null, name: 'code', kind: 'directory' }, { op: 'move', id: 'main', parent_id: 'empty', name: 'Program.java' }, { op: 'delete', id: 'dir' }, { op: 'configure', source_root: 'code', main_class: 'Program' }]);
    await sync.persist();
    const recovered = new WorkspaceSync('student-a', 'project-a', 'tab-two', initial(), transport, cache); created.push(recovered); recovered.restore(context.stored!);
    expect(recovered.current.project.source_root).toBe('code'); expect(recovered.current.nodes.find(n => n.id === 'main')?.parent_id).toBe('empty'); expect(recovered.current.nodes.some(n => n.id === 'dir')).toBe(false);
  });

  it('requires a durable local idempotency key before sending an action', async () => {
    const { sync, cache, transport } = setup(); cache.write = vi.fn(async () => { throw new Error('quota'); });
    await expect(sync.action('submit')).rejects.toThrow('quota'); expect(transport.action).not.toHaveBeenCalled(); expect(sync.cacheError).toContain('本机备份失败');
  });
});

describe('compiler diagnostics', () => {
  it('locates exact Java files and refuses ambiguous basenames', () => {
    const data = initial();
    expect(parseDiagnostics('/work/src/Main.java:12: error: missing symbol', data.nodes)).toEqual([{ path: 'src/Main.java', line: 12, message: 'error: missing symbol' }]);
    data.nodes.push({ id: 'another', project_id: 'project-a', parent_id: null, name: 'Main.java', kind: 'file', content: '' });
    expect(parseDiagnostics('Main.java:12: error', data.nodes)).toEqual([]);
  });
});
