export class ApiError extends Error {
  constructor(public status: number, message: string, public detail?: unknown) { super(message); this.name = 'ApiError' }
}

type RequestOptions = Omit<RequestInit, 'body'> & { body?: unknown }
export async function api<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const headers = new Headers(options.headers)
  headers.set('Accept', 'application/json')
  let body: BodyInit | undefined
  if (options.body !== undefined) {
    headers.set('Content-Type', 'application/json')
    body = typeof options.body === 'string' ? options.body : JSON.stringify(options.body)
  }
  let response: Response
  try { response = await fetch(`/api${path}`, { ...options, body, headers, credentials: 'same-origin' }) }
  catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error
    throw new ApiError(0, '无法连接服务器，请检查网络后重试。未同步的编辑将保留在本机。')
  }
  if (!response.ok) {
    const data = await response.json().catch(() => ({})) as { detail?: unknown }
    const detail = data.detail
    const fallback = response.status === 401 ? '登录已过期，请重新登录。' : response.status === 403 ? '当前账号没有执行此操作的权限。' : response.status === 409 ? '数据已变化，请刷新后处理冲突。' : response.status === 429 ? '操作过于频繁，请稍后重试。' : '请求失败，请重试。'
    const message = typeof detail === 'string' ? detail : Array.isArray(detail) ? detail.map((item: { msg?: string }) => item.msg || '输入不符合要求').join('；') : fallback
    if (response.status === 401 && path !== '/auth/login' && path !== '/auth/me') window.dispatchEvent(new CustomEvent('classroom:unauthorized'))
    throw new ApiError(response.status, message, detail)
  }
  if (response.status === 204) return undefined as T
  return response.json() as Promise<T>
}

export function errorMessage(error: unknown): string { return error instanceof Error ? error.message : '操作失败，请重试。' }
export async function apiList<T>(path: string): Promise<T[]> {
  const result: T[] = []
  for (let offset = 0; ; offset += 100) {
    const page = await api<T[]>(`${path}${path.includes('?') ? '&' : '?'}limit=100&offset=${offset}`)
    result.push(...page)
    if (page.length < 100) return result
  }
}
export function formatDate(value?: string | null): string {
  if (!value) return '—'
  return new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false }).format(new Date(value))
}
export function chinaDateInput(value?: string | null): string {
  if (!value) return ''
  const parts = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false }).format(new Date(value))
  return parts.replace(' ', 'T')
}
export function runLabel(run?: { status: string; result_json?: { verdict?: string } | null } | null): string {
  if (!run) return '未运行'
  const states: Record<string, string> = { queued: '排队中', dispatching: '派发中', running: '执行中', platform_error: '平台异常' }
  if (run.status !== 'finished') return states[run.status] || run.status
  const verdict = run.result_json?.verdict || ''
  const labels: Record<string, string> = { accepted: '通过', success: '完成', passed: '通过', wrong_answer: '答案不符', compilation_error: '编译失败', compile_error: '编译失败', runtime_error: '运行错误', time_limit: '执行超时', time_limit_exceeded: '执行超时', timeout: '执行超时', resource_limit: '资源超限', memory_limit_exceeded: '内存超限', output_limit_exceeded: '输出超限', platform_error: '平台异常', failed: '未通过' }
  return labels[verdict.toLowerCase()] || verdict || '已完成'
}
