export interface Project {
  template_version?: number | null;
  id: string; owner_id: string; assignment_id: string | null; name: string;
  source_root: string; main_class: string; revision: number;
  started_at?: string | null; updated_at?: string; help_requested_at?: string | null;
  help_resolved_at?: string | null; read_only?: boolean;
}
export interface WorkspaceNode {
  id: string; project_id: string; parent_id: string | null; name: string;
  kind: 'file' | 'directory'; content: string | null;
}
export interface WorkspaceData { project: Project; nodes: WorkspaceNode[]; read_only: boolean }
export type Operation =
  | { op: 'create'; id: string; parent_id: string | null; name: string; kind: 'file' | 'directory'; content?: string }
  | { op: 'update'; id: string; content: string }
  | { op: 'move'; id: string; parent_id: string | null; name: string }
  | { op: 'delete'; id: string }
  | { op: 'configure'; source_root: string; main_class: string };
export interface Snapshot {
  schema_version?: number; revision: number; source_root: string; main_class: string; toolchain?: string;
  nodes: { path: string; kind: 'file' | 'directory'; content?: string }[];
}
export interface TestCaseResult {
  name?: string; hidden?: boolean; verdict?: string; stdin?: string; expected_output?: string;
  stdout?: string; stderr?: string; compile_output?: string;
}
export interface RunResult {
  verdict?: string; stdout?: string; stderr?: string; compile_output?: string; message?: string;
  passed?: number; total?: number; cases?: TestCaseResult[];
}
export interface Run {
  id: string; project_id: string; submission_id: string | null; mode: 'manual' | 'judge';
  status: string; revision: number; created_at: string; finished_at?: string | null; result_json?: RunResult | null;
}
export interface SubmissionSummary {
  id: string; project_id: string; number: number; revision: number; submitted_at: string;
  is_late: boolean; score: number | null; feedback: string | null; reviewed_at: string | null; run?: Run | null;
}
export interface Submission extends SubmissionSummary { snapshot_json: Snapshot }
export interface Diagnostic { path: string; line: number; message: string }

export function nodePath(node: WorkspaceNode, nodes: WorkspaceNode[]): string {
  const names = [node.name]; const seen = new Set([node.id]); let parent = node.parent_id;
  while (parent) {
    const ancestor = nodes.find(n => n.id === parent);
    if (!ancestor || seen.has(ancestor.id)) break;
    seen.add(ancestor.id); names.unshift(ancestor.name); parent = ancestor.parent_id;
  }
  return names.join('/');
}

export function applyOperations(data: WorkspaceData, operations: Operation[]): WorkspaceData {
  const next = JSON.parse(JSON.stringify(data)) as WorkspaceData;
  for (const op of operations) {
    if (op.op === 'create') next.nodes.push({ ...op, project_id: next.project.id, content: op.kind === 'file' ? (op.content ?? '') : null });
    if (op.op === 'update') { const node = next.nodes.find(n => n.id === op.id); if (node) node.content = op.content; }
    if (op.op === 'move') { const node = next.nodes.find(n => n.id === op.id); if (node) { node.name = op.name; node.parent_id = op.parent_id; } }
    if (op.op === 'delete') {
      const remove = new Set([op.id]); let changed = true;
      while (changed) { changed = false; for (const n of next.nodes) if (n.parent_id && remove.has(n.parent_id) && !remove.has(n.id)) { remove.add(n.id); changed = true; } }
      next.nodes = next.nodes.filter(n => !remove.has(n.id));
    }
    if (op.op === 'configure') { next.project.source_root = op.source_root; next.project.main_class = op.main_class; }
  }
  return next;
}

export function snapshotWorkspace(snapshot: Snapshot, project: Project): WorkspaceData {
  const nodes: WorkspaceNode[] = snapshot.nodes.map(n => ({
    id: `snapshot:${n.path}`, project_id: project.id,
    parent_id: n.path.includes('/') ? `snapshot:${n.path.slice(0, n.path.lastIndexOf('/'))}` : null,
    name: n.path.split('/').pop()!, kind: n.kind, content: n.content ?? null,
  }));
  return { project: { ...project, revision: snapshot.revision, source_root: snapshot.source_root, main_class: snapshot.main_class }, nodes, read_only: true };
}

export function parseDiagnostics(output: string, nodes: WorkspaceNode[]): Diagnostic[] {
  const paths = nodes.filter(n => n.kind === 'file').map(n => nodePath(n, nodes));
  const diagnostics: Diagnostic[] = [];
  for (const line of output.split('\n')) {
    const match = line.match(/(?:^|\s)([^\s:]+\.java):(\d+):\s*(.*)/);
    if (!match) continue;
    const raw = match[1]!.replace(/\\/g, '/');
    const candidates = paths.filter(p => p === raw || raw.endsWith(`/${p}`) || p.endsWith(`/${raw}`));
    if (candidates.length === 1) diagnostics.push({ path: candidates[0]!, line: Number(match[2]), message: match[3] || '编译错误' });
  }
  return diagnostics;
}
