# 浏览器验收

运行真实 Chromium 无头浏览器，对已启动的 Docker 应用进行验收。测试创建随机前缀的教师、学生、班级与项目，不修改已有账号；初始密码仅作为子进程环境变量传给账号命令，不写入源码、报告或认证文件。测试数据保留在本地数据库，便于排查；不要对生产环境运行。

请先启动独立 QA Compose 栈，再从前端目录运行：

```sh
cd frontend
npm ci
PLAYWRIGHT_BROWSERS_PATH=/tmp/codeclassroom-playwright npx playwright install chromium
E2E_COMPOSE_ENV_FILE=/tmp/codeclassroom-qa.env \
  E2E_BASE_URL=http://127.0.0.1:8081 \
  E2E_RUNNER_ENABLED=true \
  PLAYWRIGHT_BROWSERS_PATH=/tmp/codeclassroom-playwright \
  npm run test:e2e
```

`E2E_COMPOSE_ENV_FILE` 为独立 QA 栈的 Docker Compose 环境文件绝对路径，包含对应项目名；未设置时会按 Compose 默认规则读取仓库 `.env`。请确保命令创建教师的栈与 `E2E_BASE_URL` 对应，且该地址在应用同源白名单中。`E2E_BASE_URL` 默认为 `http://127.0.0.1:8080`，不要对真实教学数据实例运行。

`E2E_RUNNER_ENABLED=true` 要求运行器实际启用，验证真实 Java 编译、输出及提交判题。省略或设为 `false` 时要求关闭运行器，验证运行按钮禁用、正式提交仍可受理及平台错误提示。测试不会通过模拟执行结果跳过环境检查。

已有独立的 Playwright Chromium 安装时，可以设置 `E2E_CHROMIUM_PATH` 指向其可执行文件，跳过重复下载。测试启动新的临时浏览器配置，不连接用户日常浏览器。

覆盖：

- 教师登录、建班、创建学生、公开及隐藏测试、发布作业；学生首次改密。
- 领取作业、Monaco 真实键盘编辑、多文件与多级目录保存、刷新恢复。
- 生产静态缓存生效后，真实离线编辑／刷新／重新联网同步；目录新建、改名、移动、递归删除和项目配置。
- 同账号两标签页冲突，保留两份内容并明确处理；登录过期后的本机草稿恢复。
- 正式提交响应丢失后复用原幂等键；后续编辑不改变冻结快照。
- 求助、教师批改、学生收到对应提交反馈；其他学生不能访问个人练习；任课教师只读可见，其他教师不可见。
- `RUNNER_MODE=disabled` 时运行按钮禁用、提交保留、评测明确 `platform_error`。
- 启用执行器时，三个 Java 文件跨两个包引用运行，刷新和选择历史记录后仍能读取真实输出；提交公开样例通过、隐藏样例失败且私密证据不泄露。

测试输入通过键盘全选与浏览器 `ClipboardEvent` 进入 Monaco，不注入编辑器模型，不接触系统剪贴板。Windows 桌面浏览器配置的全选使用 Control；文本断言规范化 CRLF / LF。测试覆盖真实业务流程及启用模式的真实 Java 执行；沙箱安全、课堂容量和故障恢复由单独测试验证。

HTML 报告位于 `frontend/playwright-report/`；页面截图在 `frontend/test-results/`。为避免保留密码请求，关闭 trace 和视频。报告与截图由 Git 忽略。

## 本轮执行状态

2026-10-10：在独立 QA Docker 栈 `http://127.0.0.1:8081`、执行器启用、真实 Chromium 156 中完整运行，**5 个场景全部通过，52.9 秒**。浏览器发现的保存状态与求助标记响应性问题已修复，并新增组件回归测试；前端单测合计 30 项通过。

本轮正式证据保存在仓库 `artifacts/v1-acceptance/`：`browser-e2e.txt`、关键截图及 `playwright-report/index.html`。课堂容量、执行隔离、Worker 恢复和备份恢复应分别查对应证据，不能由浏览器业务通过推断。

追加教师练习查看场景：从学生名单进入全班/个人练习与作业草稿，搜索筛选，读取真实运行历史，跟随学生最新保存，返回时保留班级和学生筛选；移出学生后教师端自动撤权。当前执行结果见 `artifacts/teacher-practices/`。

2026-10-10教师功能追加：原有5场景本轮再次通过；新增教师场景修正测试登录等待后单独复验1/1通过（场景23.9秒，含准备30.5秒）。主实例已更新，详情见 `docs/teacher-practices-acceptance.md`。
