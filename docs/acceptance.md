# 第一版验收记录

验收日期：2026-10-10。教师查看个人练习的追加验收见 [教师练习查看验收](teacher-practices-acceptance.md)。范围按 [第一版设计](v1-design.md) 的 A01–A17：Java 多文件编辑、可靠保存、真实执行、冻结提交、自动判题、教师批改与课堂恢复。

## 交付状态

第一版已构建并部署到当前机器，原账号和教学数据保留，真实 Java 17 执行已开启。

- 本机：[http://127.0.0.1:8080](http://127.0.0.1:8080)。
- 当前同网入口：`http://<局域网主机地址>:8080`。IP 变化时需同步更新 `.env` 的来源白名单。
- 实测宿主：macOS arm64；Docker Desktop Linux aarch64，10 CPU、8,217,317,376 字节内存（约 7.65 GiB）。
- API、PostgreSQL、Nginx、执行网关健康，Worker 运行中；两个入口 `/api/health` 均返回 `runner_enabled=true`、`runner_mode=sandbox`、`toolchain=java17`。
- 原 PostgreSQL 数据卷和数据库密码继续使用；`.env` 权限 0600、已被 Git 忽略。业务 API、数据库和执行网关不发布主机端口，只公开网页 8080。
- 真实课堂实例与 QA 分开：QA 使用独立 Compose 项目、8081、数据库卷和虚构账号。破坏性故障实验仅操作含 `qa` 标记的专用容器。

当前交付是本机/可互通内网课堂版本。尚未配置公网服务器、域名及 HTTPS，不能将内网地址当作互联网地址。电脑与 Docker 必须保持运行。普通内网 HTTP 不具备传输加密和完整离线刷新缓存；离线刷新实测在 localhost 安全上下文完成，HTTPS 部署说明见 [部署文档](deployment.md)。

## 实际验证结果

| 层次 | 结果 | 证据 |
| --- | --- | --- |
| 后端真实 PostgreSQL | 最新 174 项通过，0 跳过；包括并发、权限、保存、幂等、冻结快照、Worker 状态机 | [backend.txt](../artifacts/teacher-practices/backend.txt) |
| 前端 | 最新 32 项单测通过，TypeScript 检查与生产构建通过 | [记录](../artifacts/teacher-practices/frontend.txt)、[构建](../artifacts/teacher-practices/build.txt) |
| 真实 Chromium（首轮） | 5 个完整场景通过，52.9 秒，实际 Java 执行开启；追加场景见新增验收 | [browser-e2e.txt](../artifacts/v1-acceptance/browser-e2e.txt)、[HTML 报告](../artifacts/v1-acceptance/playwright-report/index.html) |
| 真实 API/Java/资源探针（首轮） | 20 项通过、0 失败 | [api-smoke.json](../artifacts/v1-acceptance/api-smoke.json) |
| 部署脚本实探 | 本机真实 Java、断网、无凭据/socket、主管进程输出旁路、超时、输出限制共 6 项通过后才启用 | [deployment.txt](../artifacts/v1-acceptance/deployment.txt) |
| 40 学生集中负载（首轮） | 40 次完整迭代、2,620 个 HTTP 请求、3,099 个检查全部通过；k6 退出码 0 | [指标](../artifacts/v1-acceptance/k6-40.json)、[日志](../artifacts/v1-acceptance/k6-40.log)、[资源汇总](../artifacts/v1-acceptance/k6-40-resource-summary.json) |
| Worker / 执行网关故障 | 3 种独立故障实验全部通过，均没有重复派发 | [Worker](../artifacts/v1-acceptance/worker-restart.json)、[网关失联](../artifacts/v1-acceptance/executor-pause.json)、[派发丢响应](../artifacts/v1-acceptance/dispatch-loss.json) |
| 备份恢复 | 新建验证库实际恢复；九张业务表和迁移版本全部行内容一致 | [restore-compare.txt](../artifacts/v1-acceptance/restore-compare.txt) |
| 运行实例 | 容器镜像、健康、只读/非 root/能力/发布端口与网页安全响应头实际核对 | [runtime.json](../artifacts/v1-acceptance/runtime.json) |

浏览器验证覆盖教师建班发布、学生首改密、三个 Java 文件跨两个包编译运行及历史输出、公开/隐藏判题、求助、92 分批改和学生反馈；另有真实断网编辑与刷新恢复、目录操作、双标签冲突、受理响应丢失后的幂等提交、会话失效后草稿恢复。没有通过注入执行结果替代真实运行。

本轮修复了浏览器实测发现的保存状态及求助标记不刷新的问题，补充组件回归；还修复根目录资源复制、输出含 NUL、整个子进程组 CPU 预算和监督器输出旁路等执行边界问题。最终镜像已实际更新到运行实例。

## A01–A17 对照

| 编号 | 结论与实际覆盖 |
| --- | --- |
| A01 | 通过：教师建班建学生、首次改密；PostgreSQL 会话撤销/并发验证和真实浏览器登录流程。 |
| A02 | 通过：同名独立项目及真实执行输出不串扰，两个学生分别运行。 |
| A03 | 通过：跨学生、跨班教师的项目、运行、提交、批改越权拒绝；个人练习隔离。 |
| A04 | 通过：空目录、多级目录移动/改名/递归删除、项目配置在真实刷新后保留；非法循环拒绝。 |
| A05 | 通过：PostgreSQL 并发仅一个保存成功；真实双标签冲突保留双方文本并明确处理。 |
| A06 | 通过：localhost 真正断网编辑、刷新恢复、重连同步及会话过期草稿恢复；普通内网 HTTP 不承诺完整离线刷新。 |
| A07 | 通过：Java17 两包三文件、指定主类、标准输入、UTF-8 文本资源、源码根目录为 `.`、编译错误文件/行号。 |
| A08 | 通过：运行期间继续编辑，实际运行保留点击修订号和原始快照。 |
| A09 | 通过：不可变整项目提交、重复提交幂等、浏览器丢失受理响应后恢复原提交、后续草稿保留。 |
| A10 | 通过：已有运行时提交仍受理，截止/补交规则由数据库测试覆盖；40 人集中运行及判题实际排队完成。 |
| A11 | 通过：公开/隐藏真实判题，结果绑定具体提交；隐藏输入即使被程序回显也不在学生响应泄露。 |
| A12 | 通过：教师草稿只读、按具体提交评分反馈；浏览器教师保存评分后学生可见。 |
| A13 | 通过：求助双端状态、处理、移出后撤权和教师历史保留；另一班权限不受影响。 |
| A14 | 通过：真实循环、子进程合计 CPU、输出、内存、线程、磁盘、联网、非 root、无凭据/socket、清理及其他学生继续运行。边界探针不是完整安全审计。 |
| A15 | 通过：真实 Worker 意外退出、已知 token 时网关暂时失联、真实派发响应在适配器边界丢弃三种恢复实验；状态机并发与重复结果保护另经 PostgreSQL 测试。 |
| A16 | 40 个虚构独立学生的工程基准通过，时延见下节；真实班级人数与教师可接受等待时间未提供，课堂体验由本轮最终人工验证确认。 |
| A17 | 通过：更新前备份恢复到全新验证库，九张业务表及 Alembic 全行一致；原课堂数据没有被测试数据替换。 |

## 40 人集中负载

同一轮包含保存、回读本人内容、手动真实运行、正式提交及自动判题、重复提交幂等，以及保存/执行/判题修订号核对。40 名独立账号同时开始，各完成一次完整教学操作。

| 指标 | P50 | P95 | 最大值 |
| --- | ---: | ---: | ---: |
| HTTP 请求 | 16.05 ms | 484.01 ms | 1,478.46 ms |
| Worker 排队 | 26.95 s | 53.61 s | 57.47 s |
| 手动执行总时延（含排队） | 21.57 s | 47.26 s | 57.11 s |
| 正式判题总时延（含排队） | 37.87 s | 57.08 s | 59.52 s |

HTTP 失败率和业务失败率均为 0；40 次手动运行与 40 次自动判题全部成功。默认工程阈值（手动 P95 <120 秒、判题 P95 <180 秒）通过，不代表教师已接受该等待时间。负载期间 16 次采样的中位间隔 4.20 秒，容器 CPU 合计采样峰值约 7.93 核，内存约 557.81 MiB，QA 沙箱采样并发峰值 3；采样不能证明瞬时最大值。k6 旧 JSON 中阈值 `false` 表示没有失败，实际退出码及日志的通过标记为准。

## 故障恢复

故障演练仅使用独立 QA 栈，使用真实执行网关和 Java 容器。

1. Worker 获得并持久化 token 后被 SIGKILL，再启动，原租约到期后同一运行成功恢复；耗时 32.269 秒，网关只增加 1 个任务。
2. 已知 token 时暂停执行网关 15 秒，超过 HTTP 读超时，再恢复；同一运行成功，耗时 17.842 秒，网关只增加 1 个任务。
3. 真实认证 POST 已受理后，在适配器边界故意丢弃成功响应；业务不知道 token，推进 5 次仍不重派。另一学生能真实运行。独立测试期限 15 秒后原任务保留隔离，确认远端已结束后运维释放占位，原学生可再建任务；耗时 16.677 秒。报告明确这是应用层丢弃真实响应，未实施物理 HTTP 断连。随机 schema 和私有 token 文件已清理。

故障恢复不伪造成功、不把未知远端当作已停止；无法确认的任务继续占位，避免重复执行。上述实验与 PostgreSQL 状态机/并发测试共同验证第一版恢复行为。

## 原数据与备份

更新前备份为 `backups/pre-v1-completion.dump`（敏感、Git 忽略、权限 0600）。恢复到专用新库 `classroom_restore_v1_original` 后，与更新后的原实例全行比较：账号 13、会话 13、班级 6、成员 7、作业 2、项目 5、节点 10、提交 1、运行 0，迁移版本 1，全部一致。比较包括密码哈希、源码、提交快照和反馈，仅报告数量及一致性，不输出内容。

## 镜像与复验入口

首轮部署的本地 Linux arm64 image ID（历史记录，教师功能更新后的当前 ID 见追加验收）：API/Worker `8954909b573e`，网页 `579b07b78c3b`，执行网关 `60509161d895`，固定执行镜像 `b81f40b67d48`。这些是本机内容标识，不是已发布镜像仓库 digest；amd64 尚未实跑。

首轮 QA 与当时实际课堂实例的 API、网页 image ID 一致，Nginx 版本及首页字节哈希一致。执行网关 image ID 不同（QA `d1165406…`），其网关/适配器/配置/依赖清单字节哈希及实际 Python、Docker SDK、框架依赖版本相同；课堂实例另经过 6 项真实部署探针。比对证据：[runtime-images.json](../artifacts/v1-acceptance/runtime-images.json)、[runtime-versions.json](../artifacts/v1-acceptance/runtime-versions.json)。验收结束后停止专用 QA 容器，保留卷和报告，真实课堂实例继续运行。

- 更新与执行器实探：`python3 deploy/scripts/local-up.py`。
- 后端：指定独立 PostgreSQL `TEST_DATABASE_URL` 后，在 `backend` 运行 `python -m pytest -q`；各测试使用随机 schema。
- 前端：在 `frontend` 运行 `npm test`、`npm run build`。
- 真浏览器：[运行说明](../frontend/tests/e2e/README.md)。
- 真 API、资源、负载与故障：[运行说明](../tests/acceptance/README.md)。
- 备份、恢复及 HTTPS：[部署说明](deployment.md)。

最终人工验证：继续使用原教师账号，发布一份小作业，发给同网学生；学生登录、改密、运行并提交；教师查看提交和评分，学生查看反馈。不要把 QA 的虚构账号或测试凭据发给学生。
