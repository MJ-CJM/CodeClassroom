import { test, expect, type APIRequestContext, type BrowserContext, type Page } from '@playwright/test'
import { execFileSync } from 'node:child_process'
import { randomBytes, randomUUID } from 'node:crypto'
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

// Screenshots for the normal flows are attached by closeContext. The password
// rescue flow closes its manual contexts directly so credentials are never captured.
test.use({ screenshot: 'off' })

const baseURL = process.env.E2E_BASE_URL || 'http://127.0.0.1:8080'
const runnerEnabled = process.env.E2E_RUNNER_ENABLED === 'true'
const repository = resolve(fileURLToPath(new URL('.', import.meta.url)), '../../..')
const runName = `e2e_${Date.now().toString(36)}_${randomBytes(3).toString('hex')}`
const password = () => randomBytes(20).toString('base64url')
const teacher = { username: `${runName}_teacher`, password: password() }
const mainCode = 'public class Main {\n    public static void main(String[] args) {\n        System.out.println("E2E saved version");\n    }\n}\n'
let teacherApi: APIRequestContext

async function request<T = any>(api: APIRequestContext, path: string, data?: unknown, method = data === undefined ? 'GET' : 'POST'): Promise<T> {
  const response = await api.fetch(`${baseURL}/api${path}`, { method, data, headers: { Origin: baseURL } })
  expect(response.ok(), `${method} ${path}: ${response.status()} ${await response.text()}`).toBeTruthy()
  return response.status() === 204 ? undefined as T : response.json()
}

async function login(page: Page, account: { username: string; password: string }) {
  await page.goto('/login')
  await page.getByRole('textbox', { name: '账号', exact: true }).fill(account.username)
  await page.getByLabel('密码', { exact: true }).fill(account.password)
  await page.getByRole('button', { name: /登录课堂/ }).click()
  // Login is asynchronous; callers must not navigate away before it finishes.
  await expect(page).toHaveURL(/\/(?:teacher|student)(?:[?#]|$)/)
}

async function setEditor(page: Page, code: string) {
  // Select through the real keyboard and send a browser paste event through
  // Monaco's input surface. No model or application-state injection is used.
  // Chromium's insertText treats a multiline program as typing (auto indentation
  // and auto closing braces), whereas students paste complete programs as a unit.
  const editor = page.locator('.monaco-editor').first()
  await expect(editor).toBeVisible()
  await editor.locator('.view-lines').click({ position: { x: 8, y: 8 } })
  // The Desktop Chrome profile reports Windows even on a macOS test host, so
  // Monaco binds Select All to Control rather than the host's Meta key.
  await page.keyboard.press('Control+A')
  await editor.locator('.native-edit-context, textarea.inputarea').first().evaluate((element, text) => {
    const clipboardData = new DataTransfer(); clipboardData.setData('text/plain', text)
    element.dispatchEvent(new ClipboardEvent('paste', { bubbles: true, cancelable: true, clipboardData }))
  }, code)
  await expect(page.locator('.workspace-status [role="status"]')).not.toHaveText('已保存到服务器')
}

async function saved(page: Page) {
  await expect(page.locator('.workspace-status [role="status"]')).toHaveText('已保存到服务器')
}

async function createStudent(api: APIRequestContext, suffix: string) {
  const account = { username: `${runName}_${suffix}_${randomBytes(2).toString('hex')}`, password: password() }
  const classroom = await request(api, '/classes', { name: `E2E ${suffix} ${runName}` })
  const student = await request(api, `/classes/${classroom.id}/students`, { ...account, name: `验收学生 ${suffix}` })
  return { account, classroom, student }
}

async function studentContext(browser: any, suffix: string) {
  const created = await createStudent(teacherApi, suffix)
  const context: BrowserContext = await browser.newContext({ baseURL, viewport: { width: 1440, height: 1050 } })
  await request(context.request, '/auth/login', created.account)
  const changed = password()
  await request(context.request, '/auth/password', { current_password: created.account.password, new_password: changed })
  created.account.password = changed
  await request(context.request, '/auth/login', created.account)
  return { ...created, context, page: await context.newPage() }
}

async function createPractice(api: APIRequestContext, name: string) {
  return request(api, '/projects', { name })
}

async function workspace(api: APIRequestContext, id: string) {
  return request(api, `/projects/${id}/workspace`)
}

async function closeContext(context: BrowserContext, label: string) {
  // Preserve the actual final screen even if an assertion failed. Traces are disabled
  // because they could otherwise record the temporary authentication request bodies.
  for (const [index, page] of context.pages().entries()) {
    if (page.isClosed()) continue
    try {
      const image = await page.screenshot({ fullPage: true, timeout: 5_000 })
      await test.info().attach(`${label}-${index + 1}`, { body: image, contentType: 'image/png' })
    } catch { /* A disconnected/closed page should not hide the original failure. */ }
  }
  await context.close().catch(() => undefined)
}

async function addTreeNode(page: Page, kind: 'file' | 'directory', name: string) {
  await page.getByRole('button', { name: kind === 'file' ? '+ 文件' : '+ 目录', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: kind === 'file' ? '新建文件' : '新建目录', exact: true })
  await dialog.getByRole('textbox').fill(name)
  await dialog.getByRole('button', { name: '确定', exact: true }).click()
  await expect(dialog).not.toBeVisible()
}

test.beforeAll(async ({ playwright }) => {
  const initial = password()
  const compose = ['compose']
  if (process.env.E2E_COMPOSE_ENV_FILE) compose.push('--env-file', process.env.E2E_COMPOSE_ENV_FILE)
  // Only creates a fresh generated account. The secret is passed as an environment value,
  // never a shell argument, source file, report, screenshot label or persisted auth state.
  execFileSync('docker', [...compose, 'exec', '-T', '-e', 'INITIAL_PASSWORD', 'api',
    'python', '-m', 'app.cli', 'create-teacher', teacher.username, '--name', '浏览器验收教师'], {
    cwd: repository, env: { ...process.env, INITIAL_PASSWORD: initial }, stdio: 'pipe', timeout: 30_000,
  })
  teacherApi = await playwright.request.newContext({ baseURL, extraHTTPHeaders: { Origin: baseURL } })
  await request(teacherApi, '/auth/login', { username: teacher.username, password: initial })
  await request(teacherApi, '/auth/password', { current_password: initial, new_password: teacher.password })
  await request(teacherApi, '/auth/login', teacher)
  const health = await request(teacherApi, '/health')
  expect(health.runner_enabled, 'Set E2E_RUNNER_ENABLED=true only for a deployment with its real sandbox runner enabled.').toBe(runnerEnabled)
})

test.afterAll(async () => { await teacherApi?.dispose() })

test('assignment correction, trial, offline withdrawal, trash and restoration protect the original project', async ({ browser }) => {
  test.setTimeout(180000)
  const { context, page: student, classroom } = await studentContext(browser, 'lifecycle')
  const staff = await browser.newContext({ baseURL, viewport: { width: 1440, height: 1080 } })
  const page = await staff.newPage()
  try {
    await request(staff.request, '/auth/login', teacher)
    const a = await request(teacherApi, `/classes/${classroom.id}/assignments`, { title: '版本验证' })
    await request(teacherApi, `/assignments/${a.id}/publish`, {})
    const project = await request(context.request, `/assignments/${a.id}/project`, {})
    await page.goto(`/teacher?class=${classroom.id}`)
    const row = page.locator('.teacher-assignment-row').filter({ hasText: '版本验证' })
    await expect(row).toContainText('已领取 1')
    await row.getByText('更正模板').click()
    const editor = page.getByRole('dialog', { name: '更正模板', exact: true })
    await editor.getByPlaceholder(/更正说明/).fill('增加打印示例')
    await editor.getByLabel('模板文件内容').fill(mainCode)
    if (runnerEnabled) {
      await editor.getByText('试跑当前模板').click()
      await expect(editor.locator('.trial pre')).toContainText('E2E saved version', { timeout: 45000 })
    }
    await editor.getByText('发布更正', { exact: true }).click()
    await page.getByRole('button', { name: '确认更正' }).click()
    await expect(row).toContainText('模板 v2')
    await student.goto('/student')
    await student.getByRole('button', { name: /进入工作区/ }).click()
    await student.getByText('查看新版模板').click()
    await expect(student.locator('pre.code')).toContainText('E2E saved version')
    const download = student.waitForEvent('download')
    await student.getByText('下载新版 ZIP').click()
    expect((await download).suggestedFilename()).toBe('template-v2.zip')
    await student.keyboard.press('Escape')
    await expect(student.locator('pre.code')).not.toBeVisible()
    await context.setOffline(true)
    await setEditor(student, '// offline backup')
    await expect(student.getByText('离线 · 仅保存在本机')).toBeVisible()
    await row.getByText(/更多/).click()
    await page.getByRole('menuitem', { name: '删除作业' }).click()
    await page.getByRole('button', { name: '移入回收站' }).click()
    await expect(row.getByText('恢复作业')).toBeVisible()
    await context.setOffline(false)
    await student.reload()
    const exported = student.waitForEvent('download')
    await student.getByText('导出本机未同步副本').click()
    const stream = await (await exported).createReadStream()
    let content = ''
    for await (const chunk of stream) content += chunk.toString()
    expect(content).toContain('offline backup')
    await student.goto('/student')
    await student.getByText('历史', { exact: true }).click()
    await expect(student.getByText(/查看历史/)).toBeVisible()
    await row.getByText('恢复作业').click()
    await page.locator('.el-message-box').getByText('恢复作业', { exact: true }).click()
    await expect(row.getByText('恢复作答')).toBeVisible()
    expect((await workspace(context.request, project.id)).read_only).toBe(true)
    await row.getByText('恢复作答').click()
    await page.locator('.el-message-box').getByText('恢复作答', { exact: true }).click()
    await expect(row.getByText('更正模板')).toBeVisible()
    const original = await workspace(context.request, project.id)
    expect(original.read_only).toBe(false)
    expect(original.nodes.find((n: any) => n.name === 'Main.java').content).toContain('Hello, Java!')
    await row.getByText(/更多/).click()
    await page.getByRole('menuitem', { name: '复制为新草稿' }).click()
    await page.getByRole('button', { name: '保存草稿', exact: true }).click()
    await expect(page.locator('.teacher-assignment-row')).toContainText('版本验证（副本）')
  } finally {
    await closeContext(staff, 'assignment-teacher')
    await closeContext(context, 'assignment-student')
  }
})

test('materials broadcast drafts and multi-file code; students read and run independent copies', async ({ browser }) => {
  test.setTimeout(180_000)
  const { context: studentBrowser, page: studentPage, classroom } = await studentContext(browser, 'materials')
  const teacherBrowser = await browser.newContext({ baseURL, viewport: { width: 1600, height: 1100 } })
  const teacherPage = await teacherBrowser.newPage()
  try {
    await request(teacherBrowser.request, '/auth/login', teacher)
    await teacherPage.goto(`/teacher?class=${classroom.id}&tab=materials`)
    await expect(teacherPage.getByRole('heading', { name: '课堂资料', exact: true })).toBeVisible()
    await teacherPage.getByRole('button', { name: '＋ 发布资料', exact: true }).click()
    let editor = teacherPage.getByRole('dialog', { name: '发布课堂资料', exact: true })
    await editor.getByRole('textbox', { name: '资料标题', exact: true }).fill('循环边界 Tips')
    await editor.getByRole('textbox', { name: '正文 / 课堂说明', exact: true }).fill('先检查 0、1 和最大边界。\n代码字符 <script> 也按原文显示。')
    await teacherPage.reload()
    await teacherPage.getByRole('button', { name: '恢复编辑', exact: true }).click()
    editor = teacherPage.getByRole('dialog', { name: '发布课堂资料', exact: true })
    await expect(editor.getByRole('textbox', { name: '资料标题', exact: true })).toHaveValue('循环边界 Tips')
    await expect(editor.getByRole('textbox', { name: '正文 / 课堂说明', exact: true })).toHaveValue(/先检查 0、1 和最大边界/)
    await editor.getByRole('button', { name: '保存草稿', exact: true }).click()
    await expect(editor).not.toBeVisible()
    expect(await request(studentBrowser.request, `/classes/${classroom.id}/materials`)).toEqual([])
    await teacherPage.getByRole('button', { name: '编辑资料', exact: true }).click()
    editor = teacherPage.getByRole('dialog', { name: '编辑课堂资料', exact: true })
    await editor.getByRole('button', { name: '发布给全班', exact: true }).click()
    await expect(editor).not.toBeVisible()
    await studentPage.goto('/student')
    const entry = studentPage.locator('.class-material-link').filter({ hasText: classroom.name })
    await expect(entry).toContainText('1 份资料未读')
    await entry.click()
    await studentPage.locator('.material-card').filter({ hasText: '循环边界 Tips' }).click()
    await expect(studentPage.locator('.material-body')).toContainText('代码字符 <script> 也按原文显示。')
    expect(await studentPage.locator('.material-body script').count()).toBe(0)
    await expect.poll(async () => await request(studentBrowser.request, '/materials/unread')).toEqual([])
    await teacherPage.getByRole('button', { name: '刷新资料', exact: true }).click()
    await expect(teacherPage.locator('.material-card').filter({ hasText: '循环边界 Tips' })).toContainText('1/1 已查看')

    await teacherPage.getByRole('button', { name: '＋ 发布资料', exact: true }).click()
    editor = teacherPage.getByRole('dialog', { name: '发布课堂资料', exact: true })
    await editor.getByText('案例代码', { exact: true }).click()
    await expect(editor.getByRole('radio', { name: '案例代码', exact: true })).toBeChecked()
    await editor.getByRole('textbox', { name: '资料标题', exact: true }).fill('字符串与辅助类案例')
    await editor.getByRole('textbox', { name: '正文 / 课堂说明', exact: true }).fill('先运行案例，再在自己的练习副本里修改。')
    await editor.getByText('置顶，方便课堂中随时查看', { exact: true }).click()
    await expect(editor.getByRole('checkbox', { name: '置顶，方便课堂中随时查看' })).toBeChecked()
    await editor.getByRole('textbox', { name: '文件内容', exact: true }).fill('public class Main { public static void main(String[] args) { System.out.println(Helper.message()); } }')
    await editor.locator('input[type=file]').setInputFiles([
      { name: 'Helper.java', mimeType: 'text/plain', buffer: Buffer.from('class Helper { static String message() { return "shared classroom example"; } }') },
      { name: 'notes.txt', mimeType: 'text/plain', buffer: Buffer.from('课堂案例中文说明\n') },
    ])
    await expect(editor.locator('.material-file-tabs')).toContainText('src/Helper.java')
    await expect(editor.locator('.material-file-tabs')).toContainText('notes.txt')
    await editor.getByRole('button', { name: '发布给全班', exact: true }).click()
    await expect(editor).not.toBeVisible()
    await teacherPage.screenshot({ path: 'test-results/materials-teacher.png', fullPage: true })
    await expect(studentPage.locator('.material-card').first()).toContainText('字符串与辅助类案例', { timeout: 25_000 })
    await studentPage.locator('.material-card').first().click()
    await expect(studentPage.getByRole('button', { name: '编辑资料', exact: true })).toHaveCount(0)
    await studentPage.getByRole('button', { name: 'src/Helper.java', exact: true }).click()
    await expect(studentPage.locator('.material-code-content code')).toContainText('shared classroom example')
    const downloaded = studentPage.waitForEvent('download')
    await studentPage.getByRole('button', { name: '下载全部文件', exact: true }).click()
    expect((await downloaded).suggestedFilename()).toBe('字符串与辅助类案例.zip')
    await studentPage.screenshot({ path: 'test-results/materials-student.png', fullPage: true })
    const materials = await request(teacherApi, `/classes/${classroom.id}/materials`)
    const material = materials.find((item: any) => item.kind === 'code')
    const copyResponse = studentPage.waitForResponse(r => r.url().endsWith(`/materials/${material.id}/practice`) && r.request().method() === 'POST')
    await studentPage.getByRole('button', { name: '打开我的练习副本 →', exact: true }).click()
    const project = await (await copyResponse).json()
    await expect(studentPage).toHaveURL(new RegExp(`/projects/${project.id}$`))
    if (runnerEnabled) {
      await studentPage.getByRole('button', { name: '运行项目', exact: true }).click()
      await expect(studentPage.locator('.run-results .output-block').filter({ hasText: '标准输出' })).toContainText('shared classroom example', { timeout: 45_000 })
    }
    await studentPage.getByRole('button', { name: '课堂资料', exact: true }).click()
    const reading = studentPage.getByRole('dialog', { name: '课堂资料 · 边写边看', exact: true })
    await reading.locator('.material-card').filter({ hasText: '字符串与辅助类案例' }).click()
    await expect(reading.locator('.material-code-content')).toContainText('Helper.message()')
    await expect(reading.getByRole('button', { name: '打开我的练习副本 →', exact: true })).toHaveCount(0)
    await reading.getByRole('button', { name: '关闭此对话框', exact: true }).click()
    await studentPage.screenshot({ path: 'test-results/materials-practice.png', fullPage: true })
    const original = await request(studentBrowser.request, `/projects/${project.id}/workspace`)
    await teacherPage.getByRole('button', { name: '撤回为草稿', exact: true }).click()
    await teacherPage.getByRole('button', { name: '撤回为草稿', exact: true }).last().click()
    await expect(teacherPage.getByText('已撤回为草稿，可编辑后重新发布。', { exact: true })).toBeVisible()
    expect((await studentBrowser.request.get(`${baseURL}/api/materials/${material.id}`)).status()).toBe(404)
    expect((await request(studentBrowser.request, `/projects/${project.id}/workspace`)).nodes).toEqual(original.nodes)
  } finally { await closeContext(studentBrowser, 'materials-student'); await closeContext(teacherBrowser, 'materials-teacher') }
})

test('teacher publishes, student changes password and saves a multi-file project, submits, requests help and receives review', async ({ browser }) => {
  test.setTimeout(runnerEnabled ? 150_000 : 90_000)
  const teacherContext = await browser.newContext({ baseURL, viewport: { width: 1440, height: 1050 } })
  const teacherPage = await teacherContext.newPage()
  const studentBrowser = await browser.newContext({ baseURL, viewport: { width: 1440, height: 1050 } })
  const studentPage = await studentBrowser.newPage()
  const account = { username: `${runName}_journey`, password: password() }
  const assignmentName = `多文件验收 ${runName}`
  try {
    await teacherPage.goto('/login')
    await expect(teacherPage.getByRole('button', { name: /登录课堂/ })).toBeVisible()
    await teacherPage.screenshot({ path: 'test-results/login.png', fullPage: true })
    await login(teacherPage, teacher)
    await expect(teacherPage).toHaveURL(/\/teacher$/)
    await teacherPage.getByRole('button', { name: /新建班级/ }).click()
    const classDialog = teacherPage.getByRole('dialog', { name: '新建班级', exact: true })
    await classDialog.getByRole('textbox').fill(`浏览器验收班 ${runName}`)
    await classDialog.getByRole('button', { name: '创建班级', exact: true }).click()
    await expect(classDialog).not.toBeVisible()
    await teacherPage.getByRole('tab', { name: '学生名单', exact: true }).click()
    await teacherPage.getByRole('button', { name: /添加学生/ }).click()
    const studentDialog = teacherPage.getByRole('dialog', { name: '添加学生', exact: true })
    await studentDialog.locator('.el-form input').nth(0).fill(account.username)
    await studentDialog.locator('.el-form input').nth(1).fill('浏览器验收学生')
    await studentDialog.locator('.el-form input').nth(2).fill(account.password)
    await studentDialog.getByRole('button', { name: '添加到班级', exact: true }).click()
    await expect(studentDialog).not.toBeVisible()
    await expect(teacherPage.getByText(account.username, { exact: true })).toBeVisible()

    await teacherPage.getByRole('tab', { name: '作业', exact: true }).click()
    await teacherPage.getByRole('button', { name: /新建作业/ }).click()
    const drawer = teacherPage.getByRole('dialog', { name: '新建作业', exact: true })
    await drawer.locator('input').first().fill(assignmentName)
    await drawer.getByPlaceholder('说明学习目标、输入输出要求与注意事项…').fill('请完成多文件项目，保存后提交，并主动申请老师帮助。')
    await drawer.getByRole('tab', { name: /测试用例/ }).click()
    for (const hidden of [false, true]) {
      await drawer.getByRole('button', { name: /添加测试用例/ }).click()
      const entry = drawer.locator('.test-editor').last()
      await entry.getByRole('textbox', { name: '用例名称' }).fill(hidden ? 'hidden-sentinel-name' : '公开样例')
      await entry.locator('textarea').nth(0).fill(hidden ? 'hidden-sentinel-input' : 'public input')
      await entry.locator('textarea').nth(1).fill(hidden ? 'hidden-sentinel-expected' : 'E2E saved version\n')
      if (hidden) {
        await entry.locator('.el-switch__core').click()
        await expect(entry.getByRole('switch')).toBeChecked()
      }
    }
    await drawer.getByRole('button', { name: '保存并发布', exact: true }).click()
    await teacherPage.getByRole('button', { name: '确认发布', exact: true }).click()
    await expect(drawer).not.toBeVisible()
    await expect(teacherPage.getByRole('heading', { name: assignmentName, exact: true })).toBeVisible()
    const assignments = await request(teacherContext.request, '/assignments')
    const assignment = assignments.find((item: any) => item.title === assignmentName)
    expect(assignment).toBeTruthy()

    await login(studentPage, account)
    const passwordDialog = studentPage.getByRole('dialog', { name: '设置你的新密码', exact: true })
    await expect(passwordDialog).toBeVisible()
    const replacement = password()
    await passwordDialog.locator('input').nth(0).fill(account.password)
    await passwordDialog.locator('input').nth(1).fill(replacement)
    await passwordDialog.locator('input').nth(2).fill(replacement)
    await passwordDialog.getByRole('button', { name: '修改并重新登录', exact: true }).click()
    await expect(studentPage).toHaveURL(/\/login/)
    account.password = replacement
    await login(studentPage, account)
    await expect(studentPage).toHaveURL(/\/student$/)
    await studentPage.getByRole('button', { name: /开始作答/ }).click()
    await expect(studentPage).toHaveURL(/\/projects\//)
    const projectId = studentPage.url().split('/').pop()!
    if (runnerEnabled) await expect(studentPage.getByRole('button', { name: '运行项目', exact: true })).toBeEnabled()
    else {
      await expect(studentPage.getByRole('button', { name: '运行项目', exact: true })).toBeDisabled()
      await expect(studentPage.getByText('运行服务尚未通过启用验证', { exact: false })).toBeVisible()
    }
    const exposedAssignment = await request(studentBrowser.request, `/assignments/${assignment.id}`)
    expect(JSON.stringify(exposedAssignment)).not.toContain('hidden-sentinel')
    expect(exposedAssignment.tests_json).toHaveLength(1)
    expect((await workspace(studentBrowser.request, projectId)).project.started_at).toBeNull()

    await setEditor(studentPage, mainCode)
    await saved(studentPage)
    const initialWorkspace = await workspace(studentBrowser.request, projectId)
    expect(initialWorkspace.project.started_at).not.toBeNull()
    expect(initialWorkspace.nodes.find((n: any) => n.name === 'Main.java').content.replace(/\r\n/g, '\n')).toBe(mainCode)
    await studentPage.locator('.node-name[title="src"]').click()
    await addTreeNode(studentPage, 'directory', 'demo')
    await addTreeNode(studentPage, 'file', 'Helper.java')
    await setEditor(studentPage, 'package demo;\nimport demo.util.InputHelper;\npublic class Helper { public static String text() { return InputHelper.text(); } }\n')
    await studentPage.locator('.node-name[title="demo"]').click()
    await addTreeNode(studentPage, 'directory', 'util')
    await addTreeNode(studentPage, 'file', 'InputHelper.java')
    await setEditor(studentPage, 'package demo.util;\npublic class InputHelper { public static String text() { return "E2E saved version"; } }\n')
    await studentPage.locator('.node-name[title="Main.java"]').click()
    await setEditor(studentPage, 'import demo.Helper;\npublic class Main {\n    public static void main(String[] args) { System.out.println(Helper.text()); }\n}\n')
    await saved(studentPage)
    await studentPage.reload()
    await saved(studentPage)
    const multifile = await workspace(studentBrowser.request, projectId)
    expect(multifile.nodes.filter((n: any) => n.kind === 'file')).toHaveLength(3)
    let manualRun: any
    if (runnerEnabled) {
      const runResponse = studentPage.waitForResponse(response => response.url().endsWith(`/projects/${projectId}/runs`) && response.request().method() === 'POST')
      await studentPage.getByRole('button', { name: '运行项目', exact: true }).click()
      manualRun = await (await runResponse).json()
      await expect.poll(async () => (await request(studentBrowser.request, `/runs/${manualRun.id}`)).status, { timeout: 45_000 }).toBe('finished')
      const evidence = await request(studentBrowser.request, `/runs/${manualRun.id}`)
      expect(evidence.result_json.verdict).toBe('success')
      expect(evidence.result_json.stdout).toBe('E2E saved version\n')
      await expect(studentPage.locator('.run-results .output-block').filter({ hasText: '标准输出' })).toContainText('E2E saved version')
      // Reload must fetch full run evidence; list summaries deliberately omit stdout.
      await studentPage.reload()
      await saved(studentPage)
      await expect(studentPage.locator('.run-results .output-block').filter({ hasText: '标准输出' })).toContainText('E2E saved version')
    }
    await studentPage.screenshot({ path: 'test-results/student-workspace.png', fullPage: true })

    await studentPage.getByRole('button', { name: '申请老师帮助', exact: true }).click()
    await expect(studentPage.getByText('已请求教师帮助', { exact: true })).toBeVisible()
    const submittedResponse = studentPage.waitForResponse(response => response.url().endsWith(`/projects/${projectId}/submissions`) && response.request().method() === 'POST')
    await studentPage.getByRole('button', { name: '正式提交', exact: true }).click()
    const submitted = await (await submittedResponse).json()
    if (runnerEnabled) await expect.poll(async () => (await request(studentBrowser.request, `/submissions/${submitted.id}`)).run.status, { timeout: 45_000 }).toBe('finished')
    else await expect(studentPage.locator('.run-results')).toContainText('执行服务异常')
    const completed = await request(studentBrowser.request, `/submissions/${submitted.id}`)
    expect(completed.run.status).toBe(runnerEnabled ? 'finished' : 'platform_error')
    if (runnerEnabled) {
      expect(completed.run.result_json).toMatchObject({ verdict: 'wrong_answer', passed: 1, total: 2 })
      expect(completed.run.result_json.cases[0]).toMatchObject({ verdict: 'accepted', stdout: 'E2E saved version\n' })
      expect(completed.run.result_json.cases[1]).toMatchObject({ verdict: 'failed', hidden: true })
      await studentPage.getByRole('button', { name: '历史记录', exact: true }).click()
      const history = studentPage.getByRole('dialog', { name: '提交与运行记录', exact: true })
      await history.locator('.run-card').filter({ hasText: '完成' }).getByRole('button', { name: '查看结果', exact: true }).first().click()
      await expect(studentPage.locator('.run-results .output-block').filter({ hasText: '标准输出' })).toContainText('E2E saved version')
    }
    expect(JSON.stringify(completed)).not.toContain('hidden-sentinel')
    expect(completed.snapshot_json.nodes.filter((n: any) => n.kind === 'file')).toHaveLength(3)
    await studentPage.locator('.node-name[title="Main.java"]').click()
    await setEditor(studentPage, mainCode.replace('E2E saved version', 'edited after submission'))
    await saved(studentPage)
    expect((await request(studentBrowser.request, `/submissions/${submitted.id}`)).snapshot_json).toEqual(submitted.snapshot_json)

    await teacherPage.goto(`/teacher/assignments/${assignment.id}`)
    const studentRow = teacherPage.getByRole('row').filter({ hasText: account.username })
    await expect(studentRow).toContainText('请求帮助')
    await expect(studentRow).toContainText('待批改')
    await studentRow.getByRole('button', { name: '标记已处理', exact: true }).click()
    await expect(studentRow).toContainText('已处理')
    await studentRow.getByRole('button', { name: '历史 / 批改', exact: true }).click()
    const review = teacherPage.getByRole('dialog', { name: '浏览器验收学生 · 提交与批改', exact: true })
    await review.getByRole('spinbutton', { name: '成绩', exact: true }).fill('92')
    await review.getByPlaceholder('指出已经掌握的内容，以及下一步值得改进的地方。').fill('结构清晰，请继续完善输入边界处理。')
    await review.getByRole('button', { name: '保存评分与反馈', exact: true }).click()
    await expect(studentRow).toContainText('92 分')
    await studentPage.goto('/student')
    await expect(studentPage.getByText('结构清晰，请继续完善输入边界处理。', { exact: true })).toBeVisible()
    await expect(studentPage.locator('.feedback-preview')).toContainText('92 分')
    await studentPage.screenshot({ path: 'test-results/student-feedback.png', fullPage: true })
    await review.getByRole('button', { name: '关闭', exact: true }).click()
    await teacherPage.screenshot({ path: 'test-results/teacher-progress.png', fullPage: true })
  } finally { await closeContext(teacherContext, 'teacher'); await closeContext(studentBrowser, 'student') }
})

test('offline edits survive reload and reconnect; file tree rename, move, delete and settings persist', async ({ browser }) => {
  const { context, page } = await studentContext(browser, 'offline')
  try {
    const project = await createPractice(context.request, '离线与目录验收')
    await page.goto(`/projects/${project.id}`)
    await saved(page)
    await page.waitForFunction(() => !!navigator.serviceWorker?.controller)
    page.on('dialog', dialog => dialog.accept())
    await context.setOffline(true)
    await setEditor(page, mainCode.replace('E2E saved version', 'offline recovery'))
    await expect(page.locator('.workspace-status [role="status"]')).toHaveText('离线 · 仅保存在本机')
    await page.locator('.node-name[title="src"]').click()
    await addTreeNode(page, 'directory', 'drafts')
    await addTreeNode(page, 'file', 'Note.txt')
    await setEditor(page, 'offline file preserved\n')
    await expect(page.locator('.workspace-status [role="status"]')).toHaveText('离线 · 仅保存在本机')
    // The production static app shell is cached, while API data must never be cached.
    // Reload genuinely offline after the service worker has taken control.
    await page.reload()
    await expect(page.getByText('已恢复本机未同步草稿', { exact: false })).toBeVisible()
    await expect(page.locator('.node-name[title="Note.txt"]')).toBeVisible()
    await context.setOffline(false)
    await page.getByRole('button', { name: '保存', exact: true }).click()
    await saved(page)
    let current = await workspace(context.request, project.id)
    expect(current.nodes.find((n: any) => n.name === 'Main.java').content).toContain('offline recovery')
    expect(current.nodes.find((n: any) => n.name === 'Note.txt').content.replace(/\r\n/g, '\n')).toBe('offline file preserved\n')

    await page.locator('.node-name[title="Note.txt"]').click()
    await page.getByRole('button', { name: '重命名', exact: true }).click()
    let dialog = page.getByRole('dialog', { name: '重命名', exact: true })
    await dialog.getByRole('textbox').fill('Renamed.txt')
    await dialog.getByRole('button', { name: '确定', exact: true }).click()
    await page.getByRole('button', { name: '移动', exact: true }).click()
    dialog = page.getByRole('dialog', { name: '移动文件或目录', exact: true })
    await dialog.locator('.el-select__wrapper').click()
    await page.getByRole('option', { name: '项目根目录', exact: true }).click()
    await dialog.getByRole('button', { name: '确定', exact: true }).click()
    await saved(page)
    current = await workspace(context.request, project.id)
    expect(current.nodes.find((n: any) => n.name === 'Renamed.txt').parent_id).toBeNull()
    await page.locator('.node-name[title="drafts"]').click()
    await addTreeNode(page, 'file', 'Disposable.txt')
    await page.locator('.node-name[title="drafts"]').click()
    await page.getByRole('button', { name: '删除', exact: true }).click()
    await expect(page.getByText('及其中全部文件、子目录', { exact: false })).toBeVisible()
    await page.getByRole('dialog', { name: '确认删除', exact: true }).getByRole('button', { name: '删除', exact: true }).click()
    await saved(page)
    current = await workspace(context.request, project.id)
    expect(current.nodes.some((n: any) => ['drafts', 'Disposable.txt'].includes(n.name))).toBe(false)
    await page.getByRole('button', { name: '项目设置', exact: true }).click()
    dialog = page.getByRole('dialog', { name: '项目设置', exact: true })
    await dialog.getByRole('textbox').fill('demo.Main')
    await dialog.getByRole('button', { name: '保存设置', exact: true }).click()
    await saved(page)
    await page.reload()
    await expect(page.locator('.workspace-status')).toContainText('主类：demo.Main')
  } finally { await closeContext(context, 'offline-workspace') }
})

test('two browser tabs preserve conflicting copies and require explicit resolution', async ({ browser }) => {
  const { context, page } = await studentContext(browser, 'conflict')
  try {
    const project = await createPractice(context.request, '多标签冲突验收')
    await page.goto(`/projects/${project.id}`)
    await saved(page)
    const second = await context.newPage()
    await second.goto(`/projects/${project.id}`)
    await saved(second)
    await setEditor(page, mainCode.replace('E2E saved version', 'first tab committed'))
    await saved(page)
    await setEditor(second, mainCode.replace('E2E saved version', 'second tab retained'))
    await expect(second.locator('.workspace-status [role="status"]')).toHaveText('版本冲突 · 本地内容已保留')
    expect((await workspace(context.request, project.id)).nodes.find((n: any) => n.name === 'Main.java').content).toContain('first tab committed')
    await second.getByRole('button', { name: '处理冲突', exact: true }).click()
    const conflict = second.getByRole('dialog').filter({ hasText: '导出本地副本' })
    await expect(conflict).toContainText('second tab retained')
    await expect(conflict).toContainText('first tab committed')
    for (const summary of await conflict.locator('summary').filter({ hasText: 'Main.java' }).all()) await summary.click()
    await second.screenshot({ path: 'test-results/workspace-conflict.png', fullPage: true })
    await conflict.getByRole('button', { name: '改用服务器版本', exact: true }).click()
    await second.getByRole('dialog', { name: '确认处理冲突', exact: true }).getByRole('button', { name: '确认', exact: true }).click()
    await saved(second)
    expect((await workspace(context.request, project.id)).nodes.find((n: any) => n.name === 'Main.java').content).toContain('first tab committed')
  } finally { await closeContext(context, 'conflict-tabs') }
})

test('response-loss submission retries reuse one immutable submission while later edits remain drafts', async ({ browser }) => {
  const { context, page, classroom } = await studentContext(browser, 'retry')
  try {
    const assignment = await request(teacherApi, `/classes/${classroom.id}/assignments`, {
      title: '提交响应丢失验收', description: '无自动测试，等待人工批改',
      template_json: { source_root: 'src', main_class: 'Main', nodes: [{ path: 'src', kind: 'directory' }, { path: 'src/Main.java', kind: 'file', content: mainCode }] }, tests_json: [],
    })
    await request(teacherApi, `/assignments/${assignment.id}/publish`, {})
    const project = await request(context.request, `/assignments/${assignment.id}/project`, {})
    await page.goto(`/projects/${project.id}`)
    await saved(page)
    let lost = false
    const submittedBodies: any[] = []
    await page.route(`**/api/projects/${project.id}/submissions`, async route => {
      if (route.request().method() !== 'POST') return route.continue()
      submittedBodies.push(route.request().postDataJSON())
      if (!lost) { lost = true; const response = await route.fetch(); expect(response.status()).toBe(201); await route.abort('connectionreset') }
      else await route.continue()
    })
    await page.getByRole('button', { name: '正式提交', exact: true }).click()
    await expect(page.getByRole('button', { name: '重试原提交', exact: true })).toBeVisible()
    await expect(page.getByText('上次提交的受理结果尚未确认', { exact: false })).toBeVisible()
    await setEditor(page, mainCode.replace('E2E saved version', 'after uncertain submission'))
    await page.getByRole('button', { name: '重试原提交', exact: true }).click()
    await saved(page)
    expect(submittedBodies).toHaveLength(2)
    expect(submittedBodies[0].idempotency_key).toBe(submittedBodies[1].idempotency_key)
    const history = await request(context.request, `/projects/${project.id}/submissions`)
    expect(history).toHaveLength(1)
    const frozen = await request(context.request, `/submissions/${history[0].id}`)
    expect(frozen.snapshot_json.nodes.find((n: any) => n.path === 'src/Main.java').content.replace(/\r\n/g, '\n')).toBe(mainCode)
    expect((await workspace(context.request, project.id)).nodes.find((n: any) => n.name === 'Main.java').content).toContain('after uncertain submission')
  } finally { await closeContext(context, 'submission-retry') }
})

test('session expiry preserves local edits through re-login and other students cannot read the project', async ({ browser }) => {
  const { context, page, account } = await studentContext(browser, 'session')
  const other = await studentContext(browser, 'other')
  try {
    const project = await createPractice(context.request, '重新登录恢复验收')
    await page.goto(`/projects/${project.id}`)
    await saved(page)
    await context.setOffline(true)
    await setEditor(page, mainCode.replace('E2E saved version', 'login recovery'))
    await expect(page.locator('.workspace-status [role="status"]')).toHaveText('离线 · 仅保存在本机')
    // Expiration is simulated by clearing the browser session cookie, not by logging out
    // through the UI, whose explicit confirmation intentionally deletes local drafts.
    await context.clearCookies()
    page.on('dialog', dialog => dialog.accept())
    await context.setOffline(false)
    // Expiration redirects after persisting the draft; a no-longer-authenticated
    // student does not need to approve leaving an inaccessible workspace.
    await expect(page).toHaveURL(/\/login/)
    await page.getByRole('textbox', { name: '账号', exact: true }).fill(account.username)
    await page.getByLabel('密码', { exact: true }).fill(account.password)
    await page.getByRole('button', { name: /登录课堂/ }).click()
    await expect(page).toHaveURL(new RegExp(`/projects/${project.id}`))
    await saved(page)
    expect((await workspace(context.request, project.id)).nodes.find((n: any) => n.name === 'Main.java').content).toContain('login recovery')
    const forbidden = await other.context.request.get(`${baseURL}/api/projects/${project.id}/workspace`)
    expect(forbidden.status()).toBe(404)
    const teachingView = await teacherApi.get(`${baseURL}/api/projects/${project.id}/workspace`)
    expect(teachingView.status()).toBe(200)
    expect((await teachingView.json()).read_only).toBe(true)
    const run = await context.request.post(`${baseURL}/api/projects/${project.id}/runs`, { headers: { Origin: baseURL }, data: { expected_revision: (await workspace(context.request, project.id)).project.revision, stdin: '', idempotency_key: randomUUID() } })
    expect(runnerEnabled ? [202] : [202, 503]).toContain(run.status())
    if (run.status() === 202) {
      const accepted = await run.json()
      await expect.poll(async () => (await request(context.request, `/runs/${accepted.id}`)).status, { timeout: 45_000 }).toBe(runnerEnabled ? 'finished' : 'platform_error')
      if (runnerEnabled) {
        const evidence = await request(context.request, `/runs/${accepted.id}`)
        expect(evidence.result_json.verdict).toBe('success')
        expect(evidence.result_json.stdout).toBe('login recovery\n')
      }
      expect((await other.context.request.get(`${baseURL}/api/runs/${accepted.id}`)).status()).toBe(404)
    }
  } finally { await closeContext(context, 'relogin-workspace'); await other.context.close() }
})


test('teacher inspects personal practice and assignment drafts, follows saved edits and loses access after removal', async ({ browser }) => {
  const { classroom, student, context, page, account } = await studentContext(browser, 'teacher_practice')
  const teacherContext = await browser.newContext({ baseURL, viewport: { width: 1440, height: 1050 } })
  const teacherPage = await teacherContext.newPage()
  try {
    const project = await createPractice(context.request, '课上自由练习')
    const assignment = await request(teacherApi, `/classes/${classroom.id}/assignments`, { title: '本班作业草稿' })
    await request(teacherApi, `/assignments/${assignment.id}/publish`, {})
    await request(context.request, `/assignments/${assignment.id}/project`, {})
    await page.goto(`/projects/${project.id}`)
    await saved(page)
    await setEditor(page, mainCode.replace('E2E saved version', 'Teacher sees saved practice'))
    await saved(page)
    if (runnerEnabled) {
      await page.getByRole('button', { name: '运行项目', exact: true }).click()
      await expect(page.locator('.run-results')).toContainText('运行成功', { timeout: 45_000 })
    }
    await login(teacherPage, teacher)
    await expect(teacherPage).toHaveURL(/\/teacher$/)
    await teacherPage.goto(`/teacher?class=${classroom.id}`)
    await teacherPage.getByRole('tab', { name: '学生名单', exact: true }).click()
    const studentRow = teacherPage.getByRole('row').filter({ hasText: account.username })
    await studentRow.getByRole('button', { name: '查看练习与草稿', exact: true }).click()
    await expect(teacherPage.getByRole('tab', { name: '练习与草稿', exact: true })).toHaveAttribute('aria-selected', 'true')
    const projectRow = teacherPage.getByRole('row').filter({ hasText: '课上自由练习' })
    await expect(projectRow).toBeVisible()
    await expect(teacherPage.getByRole('row').filter({ hasText: '本班作业草稿' })).toBeVisible()
    await teacherPage.getByRole('textbox', { name: '搜索练习', exact: true }).fill('课上自由')
    await expect(projectRow).toBeVisible()
    await expect(teacherPage.getByRole('row').filter({ hasText: '本班作业草稿' })).toHaveCount(0)
    await teacherPage.getByRole('textbox', { name: '搜索练习', exact: true }).fill('')
    await expect(teacherPage.getByRole('row').filter({ hasText: '本班作业草稿' })).toBeVisible()
    await teacherPage.screenshot({ path: 'test-results/teacher-practices.png', fullPage: true })
    await projectRow.getByRole('button', { name: '查看草稿 →', exact: true }).click()
    await expect(teacherPage.locator('.workspace-status [role="status"]')).toHaveText('只读')
    await expect(teacherPage.getByRole('button', { name: '保存', exact: true })).toHaveCount(0)
    await expect(teacherPage.getByRole('button', { name: '运行项目', exact: true })).toHaveCount(0)
    await expect(teacherPage.locator('.view-lines')).toContainText('Teacher sees saved practice')
    if (runnerEnabled) await expect(teacherPage.locator('.run-results')).toContainText('Teacher sees saved practice')
    await setEditor(page, mainCode.replace('E2E saved version', 'Teacher follows new saved draft'))
    await saved(page)
    await expect(teacherPage.locator('.view-lines')).toContainText('Teacher follows new saved draft', { timeout: 15_000 })
    await teacherPage.screenshot({ path: 'test-results/teacher-practice-workspace.png', fullPage: true })
    await teacherPage.getByRole('button', { name: '← 工作台', exact: true }).click()
    await expect(teacherPage.getByRole('tab', { name: '练习与草稿', exact: true })).toHaveAttribute('aria-selected', 'true')
    await expect(teacherPage.getByRole('row').filter({ hasText: '课上自由练习' })).toBeVisible()
    await teacherPage.getByRole('row').filter({ hasText: '课上自由练习' }).getByRole('button', { name: '查看草稿 →', exact: true }).click()
    await expect(teacherPage.locator('.workspace-status [role="status"]')).toHaveText('只读')
    await request(teacherApi, `/classes/${classroom.id}/students/${student.id}`, undefined, 'DELETE')
    await expect(teacherPage.getByText('无法打开项目', { exact: true })).toBeVisible({ timeout: 15_000 })
    expect((await context.request.get(`${baseURL}/api/projects/${project.id}/workspace`)).status()).toBe(200)
    expect((await teacherContext.request.get(`${baseURL}/api/projects/${project.id}/workspace`)).status()).toBe(404)
  } finally { await closeContext(teacherContext, 'teacher-practice'); await closeContext(context, 'student-practice') }
})

test('student reopens personal practices from home links and buttons with isolated multi-file saves', async ({ browser }) => {
  const { context, page } = await studentContext(browser, 'home_practices')
  try {
    const first = await createPractice(context.request, `首页练习一 ${runName}`)
    const second = await createPractice(context.request, `首页练习二 ${runName}`)
    await page.goto('/student')
    await page.locator('.practice-row').filter({ hasText: first.name }).getByRole('link', { name: first.name, exact: true }).click()
    await expect(page).toHaveURL(new RegExp(`/projects/${first.id}$`))
    await saved(page)
    await page.locator('.node-name[title="src"]').click()
    await addTreeNode(page, 'directory', 'demo')
    await addTreeNode(page, 'file', 'Helper.java')
    await setEditor(page, 'package demo;\npublic class Helper { public static String text() { return "home practice one"; } }\n')
    await saved(page)
    await page.locator('.node-name[title="Main.java"]').click()
    await setEditor(page, 'import demo.Helper;\npublic class Main { public static void main(String[] args) { System.out.println(Helper.text()); } }\n')
    await saved(page)
    await page.reload()
    await saved(page)
    await expect(page.locator('.view-lines')).toContainText('Helper.text()')
    await expect(page.locator('.node-name[title="demo"]')).toBeVisible()
    if (runnerEnabled) {
      await page.getByRole('button', { name: '运行项目', exact: true }).click()
      await expect(page.locator('.run-results')).toContainText('home practice one', { timeout: 45_000 })
    }
    await page.getByRole('button', { name: '← 工作台', exact: true }).click()
    await expect(page).toHaveURL(/\/student$/)
    await page.locator('.practice-row').filter({ hasText: second.name }).getByRole('button', { name: '打开 →', exact: true }).click()
    await expect(page).toHaveURL(new RegExp(`/projects/${second.id}$`))
    await saved(page)
    await expect(page.locator('.node-name[title="demo"]')).toHaveCount(0)
    await setEditor(page, mainCode.replace('E2E saved version', 'home practice two'))
    await saved(page)
    await page.getByRole('button', { name: '← 工作台', exact: true }).click()
    await expect(page).toHaveURL(/\/student$/)
    await page.locator('.practice-row').filter({ hasText: first.name }).getByRole('button', { name: '打开 →', exact: true }).click()
    await saved(page)
    await expect(page.locator('.view-lines')).toContainText('Helper.text()')
    await expect(page.locator('.view-lines')).not.toContainText('home practice two')
  } finally { await closeContext(context, 'student-home-practices') }
})

test('teacher personal practice remains in the own-project list after save and return', async ({ browser }) => {
  const context = await browser.newContext({ baseURL, viewport: { width: 1440, height: 1050 } })
  const page = await context.newPage()
  try {
    await login(page, teacher)
    await page.getByRole('button', { name: '＋ 新建教师练习', exact: true }).click()
    const prompt = page.getByRole('dialog', { name: '新建教师练习', exact: true })
    const name = `教师 if-else ${runName}`
    await prompt.getByRole('textbox').fill(name)
    await prompt.getByRole('button', { name: '创建并打开', exact: true }).click()
    await saved(page)
    await expect(page.getByText('教师个人练习 · 可编辑', { exact: false })).toBeVisible()
    await setEditor(page, mainCode.replace('E2E saved version', 'teacher own saved project'))
    await saved(page)
    await page.getByRole('button', { name: '← 工作台', exact: true }).click()
    await expect(page).toHaveURL(/\/teacher$/)
    await page.reload()
    const row = page.locator('.teacher-personal-practices .practice-row').filter({ hasText: name })
    await expect(row).toBeVisible()
    await row.getByRole('button', { name: '打开 →', exact: true }).click()
    await saved(page)
    await expect(page.locator('.view-lines')).toContainText('teacher own saved project')
    await expect(page.getByRole('button', { name: '运行项目', exact: true })).toBeVisible()
  } finally { await closeContext(context, 'teacher-own-practice') }
})

test.describe('student password rescue', () => {
  // The success dialog intentionally reveals a newly generated test credential.
  // Do not capture its pixels, including failure screenshots.
  test('teacher resets a generated student account and it must change its temporary password', async ({ browser }) => {
    const { context: studentBrowser, page: studentPage, classroom, account } = await studentContext(browser, 'password_rescue')
    const teacherBrowser = await browser.newContext({ baseURL, viewport: { width: 1440, height: 1050 } })
    const teacherPage = await teacherBrowser.newPage()
    try {
      await login(teacherPage, teacher)
      // A click only dispatches login. Wait for the authenticated navigation
      // before a full page.goto can cancel the request or read an unset cookie.
      await expect(teacherPage).toHaveURL(/\/teacher$/)
      await teacherPage.goto(`/teacher?class=${classroom.id}&tab=students`)
      await expect(teacherPage.getByRole('tab', { name: '学生名单', exact: true })).toHaveAttribute('aria-selected', 'true')
      const row = teacherPage.getByRole('row').filter({ hasText: account.username })
      await expect(row).toBeVisible()
      await row.getByRole('button', { name: `重置 ${account.username} 的密码`, exact: true }).click()
      const confirmation = teacherPage.getByRole('dialog', { name: '重置学生密码', exact: true })
      await expect(confirmation).toContainText(account.username)
      await confirmation.getByRole('button', { name: '确认重置密码', exact: true }).click()
      const result = teacherPage.getByRole('dialog', { name: '临时密码 · 仅显示一次', exact: true })
      await expect(result).toBeVisible()
      const temporary = await result.locator('.temporary-password').innerText()
      await result.getByRole('button', { name: '已记录，关闭', exact: true }).click()
      await expect(result).not.toBeVisible()
      await expect(teacherPage.locator('.temporary-password')).toHaveCount(0)
      await expect(row).toContainText('待修改密码')
      expect((await studentBrowser.request.get(`${baseURL}/api/auth/me`)).status()).toBe(401)
      expect((await studentBrowser.request.post(`${baseURL}/api/auth/login`, { headers: { Origin: baseURL }, data: account })).status()).toBe(401)
      await login(studentPage, { username: account.username, password: temporary })
      const passwordDialog = studentPage.getByRole('dialog', { name: '设置你的新密码', exact: true })
      await expect(passwordDialog).toBeVisible()
      const nextPassword = password()
      const inputs = passwordDialog.locator('input')
      await inputs.nth(0).fill(temporary)
      await inputs.nth(1).fill(nextPassword)
      await inputs.nth(2).fill(nextPassword)
      await passwordDialog.getByRole('button', { name: '修改并重新登录', exact: true }).click()
      await expect(studentPage).toHaveURL(/\/login/)
      await login(studentPage, { username: account.username, password: nextPassword })
      await expect(studentPage).toHaveURL(/\/student$/)
    } finally { await teacherBrowser.close(); await studentBrowser.close() }
  })
})

test('student account and English name logins preserve one saved multi-file workspace', async ({ browser }) => {
  test.setTimeout(120_000)
  const account = { username: `${runName}_alias_${randomBytes(2).toString('hex')}`, password: password() }
  const englishName = `Alias${Date.now().toString(36)}_${randomBytes(3).toString('hex')}`
  const classroom = await request(teacherApi, '/classes', { name: `English login ${runName}` })
  const student = await request(teacherApi, `/classes/${classroom.id}/students`, { ...account, name: englishName })
  const context = await browser.newContext({ baseURL, viewport: { width: 1440, height: 1050 } })
  const page = await context.newPage()
  try {
    // The alternative name must not bypass first-login password replacement.
    await login(page, { username: englishName.toUpperCase(), password: account.password })
    const forced = page.getByRole('dialog', { name: '设置你的新密码', exact: true })
    await expect(forced).toBeVisible()
    const initialIdentity = await request(context.request, '/auth/me')
    expect(initialIdentity.id).toBe(student.id)
    expect(initialIdentity.username).toBe(account.username)
    expect(initialIdentity.must_change_password).toBe(true)
    const currentPassword = password()
    const inputs = forced.locator('input')
    await inputs.nth(0).fill(account.password)
    await inputs.nth(1).fill(currentPassword)
    await inputs.nth(2).fill(currentPassword)
    await forced.getByRole('button', { name: '修改并重新登录', exact: true }).click()
    await expect(page).toHaveURL(/\/login/)

    // Use the original account to create and save the project through the UI.
    await login(page, { username: account.username, password: currentPassword })
    const originalIdentity = await request(context.request, '/auth/me')
    expect(originalIdentity.id).toBe(student.id)
    expect(originalIdentity.must_change_password).toBe(false)
    await page.getByRole('button', { name: '＋ 新建练习', exact: true }).click()
    const dialog = page.getByRole('dialog', { name: '新建个人练习', exact: true })
    const projectName = `双入口多文件练习 ${runName}`
    await dialog.locator('input').fill(projectName)
    const created = page.waitForResponse(response => new URL(response.url()).pathname === '/api/projects' && response.request().method() === 'POST')
    await dialog.getByRole('button', { name: '创建并打开', exact: true }).click()
    const project = await (await created).json()
    await expect(page).toHaveURL(new RegExp(`/projects/${project.id}$`))
    await saved(page)
    await page.locator('.node-name[title="src"]').click()
    await addTreeNode(page, 'directory', 'demo')
    await addTreeNode(page, 'file', 'Helper.java')
    await setEditor(page, 'package demo;\npublic class Helper { public static String text() { return "same workspace after alias login"; } }\n')
    await saved(page)
    await page.locator('.node-name[title="Main.java"]').click()
    await setEditor(page, 'import demo.Helper;\npublic class Main { public static void main(String[] args) { System.out.println(Helper.text()); } }\n')
    await saved(page)
    const originalWorkspace = await workspace(context.request, project.id)

    for (const alias of [`  ${englishName.toUpperCase()}  `, englishName.toLowerCase()]) {
      await request(context.request, '/auth/logout', {}, 'POST')
      await login(page, { username: alias, password: currentPassword })
      const identity = await request(context.request, '/auth/me')
      expect(identity.id).toBe(student.id)
      expect(identity.username).toBe(account.username)
      expect(identity.must_change_password).toBe(false)
      await page.locator('.practice-row').filter({ hasText: projectName }).getByRole('link', { name: projectName, exact: true }).click()
      await expect(page).toHaveURL(new RegExp(`/projects/${project.id}$`))
      await saved(page)
      await expect(page.locator('.view-lines')).toContainText('Helper.text()')
      await expect(page.locator('.node-name[title="demo"]')).toBeVisible()
      const reopened = await workspace(context.request, project.id)
      expect(reopened.project.owner_id).toBe(student.id)
      expect(reopened.project.revision).toBe(originalWorkspace.project.revision)
      expect(reopened.nodes).toEqual(originalWorkspace.nodes)
    }
  } finally { await closeContext(context, 'english-name-workspace') }
})

test('teachers can withdraw, import saved practice, recover edits and reject stale saves', async ({ browser }) => {
  test.setTimeout(120000)
  const staff = await browser.newContext({ baseURL, viewport: { width: 1440, height: 1080 } })
  const page = await staff.newPage()
  try {
    await request(staff.request, '/auth/login', teacher)
    const c = await request(teacherApi, '/classes', { name: '备课验收' })
    const a = await request(teacherApi, `/classes/${c.id}/assignments`, { title: '待撤回' })
    const url = `/assignments/${a.id}`
    await request(teacherApi, url + '/publish', {})
    await request(teacherApi, url + '/project', {})
    await createPractice(teacherApi, '备课练习')
    await page.goto(`/teacher?class=${c.id}`)
    const row = page.locator('.teacher-assignment-row')
    await row.getByText(/更多/).click()
    await page.getByRole('menuitem', { name: '撤回为草稿' }).click()
    await page.locator('.el-message-box').getByRole('button', { name: '撤回为草稿' }).click()
    await row.getByText('编辑与发布').click()
    const drawer = page.getByRole('dialog', { name: '编辑作业草稿' })
    await drawer.getByRole('tab', { name: '项目模板' }).click()
    await drawer.locator('.trial .el-select').first().click()
    await page.getByRole('option', { name: /备课练习/ }).click()
    await drawer.getByText('从我的练习生成模板').click()
    await page.getByRole('button', { name: '使用这些文件' }).click()
    await drawer.getByRole('tab', { name: '作业要求' }).click()
    await drawer.locator('input').first().fill('修改未保存')
    await drawer.getByRole('button', { name: '关闭', exact: true }).last().click()
    await page.getByRole('button', { name: '继续编辑' }).click()
    await page.reload()
    await page.getByText(/草稿 · 1/).click()
    await row.getByText('编辑与发布').click()
    await page.getByRole('button', { name: '恢复编辑' }).click()
    await expect(drawer.locator('input').first()).toHaveValue('修改未保存')
    await request(teacherApi, url, { expected_revision: 3, title: '其他页面已保存' }, 'PATCH')
    await drawer.getByRole('button', { name: '保存草稿' }).click()
    await expect(drawer).toContainText('作业已被修改')
    await expect(drawer.locator('input').first()).toHaveValue('修改未保存')
    expect((await request(teacherApi, url)).title).toBe('其他页面已保存')
  } finally { await closeContext(staff, 'assignment-drafts') }
})
