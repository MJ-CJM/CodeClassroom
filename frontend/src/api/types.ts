export interface User { id: string; username: string; name: string; role: 'student' | 'teacher'; must_change_password: boolean }
export interface Classroom { id: string; name: string; teacher_id: string; archived_at: string | null }
export interface MaterialFile { path: string; content: string }
export interface MaterialSummary { id: string; class_id: string; kind: 'tip' | 'note' | 'code'; title: string; preview: string; pinned: boolean; revision: number; published_at: string | null; created_at: string; updated_at: string; unread: boolean; file_count: number; read_count?: number; student_count?: number }
export interface Material extends MaterialSummary { body: string; files: MaterialFile[]; source_root: string; main_class: string }
export interface TemplateNode { path: string; kind: 'directory' | 'file'; content?: string }
export interface ProjectTemplate { source_root: string; main_class: string; nodes: TemplateNode[] }
export interface TestCase { id: string; name: string; stdin: string; expected_output: string; hidden: boolean }
export interface Assignment {
  revision: number; template_version: number; deleted_at: string | null; updated_at: string | null
  claimed?: number; submitted?: number; pending?: number; demonstration?: number | null
  corrections?: { version: number; note: string; created_at: string }[]
  original_template?: ProjectTemplate
  id: string; class_id: string; title: string; description: string; template_json: ProjectTemplate; tests_json: TestCase[]; deadline: string | null; allow_late: boolean; published_at: string | null; archived_at: string | null; toolchain: string }
export interface Project { id: string; owner_id: string; assignment_id: string | null; name: string; source_root: string; main_class: string; revision: number; started_at: string | null; updated_at: string; help_requested_at: string | null; help_resolved_at: string | null; read_only?: boolean }
export interface CaseResult { name: string; hidden: boolean; verdict: string; stdin?: string; expected_output?: string; stdout?: string; stderr?: string; compile_output?: string }
export interface RunResult { verdict?: string; stdout?: string; stderr?: string; compile_output?: string; message?: string; passed?: number; total?: number; cases?: CaseResult[] }
export interface Run { id: string; project_id: string; submission_id: string | null; mode: 'manual' | 'judge'; status: 'queued' | 'dispatching' | 'running' | 'finished' | 'platform_error'; revision: number; created_at: string; finished_at: string | null; result_json: RunResult | null }
export interface Snapshot extends ProjectTemplate { schema_version: number; revision: number; toolchain: string }
export interface Submission { id: string; project_id: string; number: number; snapshot_json: Snapshot; submitted_at: string; is_late: boolean; score: number | null; feedback: string | null; reviewed_at: string | null; run?: Run | null }
export type SubmissionSummary = Omit<Submission, 'snapshot_json'> & { snapshot_json?: Snapshot; revision?: number }
export interface ProgressRow { member_active?: boolean; student: User; project: Project | null; latest_run: Run | null; latest_submission: SubmissionSummary | null; consecutive_failures: number }
