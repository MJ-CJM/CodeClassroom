# 部署后独立 API 验收

`api_smoke.py` 使用 Python 标准库，直接访问实际部署的 API 并运行 Java。默认目标为独立 QA 栈 `http://127.0.0.1:8081`。提供仅含 `username` / `password` 的权限为 0600 的 JSON 文件，账号必须是专用验收教师，且已完成首次改密。不要提供真实教学账号。

```sh
python3 tests/acceptance/api_smoke.py \
  --credentials /安全临时目录/qa-teacher.json \
  --report artifacts/acceptance/api-smoke.json
```

脚本只创建随机前缀的班级、学生、作业和个人项目；不读取或修改已有课堂资源。测试数据保留在 QA 数据库用于排查。测试记录不包含账号密码、隐藏测试值或实际学生代码。

覆盖真实 Java17、多包三文件、UTF-8 资源、根目录源码、标准输入、编译错误文件和行号、运行期间编辑、两名学生隔离、保存冲突、冻结与幂等提交、公开和隐藏用例、隐藏输入回显过滤、求助、评分反馈、移出班级撤权。资源探针覆盖循环、子进程合计 CPU、内存、线程、输出、NUL 输出、主管进程输出旁路、磁盘、metadata 网络连接，以及非 root、凭据和 Docker socket 边界；最后检查文件清理和其他学生继续执行。这些探针不能替代完整沙箱安全审计。浏览器交互、Worker 重启和备份恢复需分别验证。

## 集中负载

先创建专用作业和独立学生账号，每个账号完成首次改密。输出账号文件使用独占创建、权限 0600；拒绝覆盖已有文件。

```sh
python3 tests/acceptance/api_smoke.py \
  --credentials /安全临时目录/qa-teacher.json \
  --prepare-load 40 --accounts-out tests/load/accounts.qa.json
```

记录返回的 `assignment_id`，使用 k6 运行。脚本会等待手动运行和正式提交判题都完成，核对两者的修订号、真实执行成功、全部测试通过以及重复提交幂等。默认 P95 上限为手动运行 120 秒、判题 180 秒，可按教师可接受等待时间配置 `RUN_P95_MS` / `GRADE_P95_MS`。这两个阈值是工程测试的默认值，实际课堂容量仍以记录的机器、人数和等待时间为准。

```sh
k6 run -e BASE_URL=http://127.0.0.1:8081 \
  -e ASSIGNMENT_ID=上述ID -e ACCOUNTS_FILE=/绝对路径/accounts.qa.json \
  -e STUDENTS=40 tests/load/classroom.js
```

本机没有 k6 时可以使用 `grafana/k6` 容器，通过 `BASE_URL=http://host.docker.internal:8081` 和 `ORIGIN=http://127.0.0.1:8081` 区分连接地址与站点允许来源。将测试脚本和账号文件只读挂载到容器，并用 `--summary-export` 保存指标；不要输出账号文件内容。课堂负载统计包含 API 时延、业务 Worker 排队、手动执行总时延、正式判题总时延、失败率和 P50/P95/P99。

`tests/load/run_classroom.py --assignment 上述ID --accounts tests/load/accounts.qa.json --students 40` 可直接运行已固定镜像 digest 的官方 k6 容器，并周期采样 Docker CPU、内存、PID 和专用 QA 沙箱数量。每次采样后等待 2 秒；实际间隔还包括 Docker stats 命令耗时，应按报告时间戳核对。指标、运行日志、机器规格、应用镜像 ID 和资源采样写入 `artifacts/v1-acceptance/`；不采集容器环境变量或源码。

`SAVE_ONLY=true` 只跳过创建手动运行和等待结果。正式提交仍遵守作业的自动判题规则，不能用于证明执行服务容量；纯业务负载应使用没有自动测试的专用作业。

## Worker 意外退出恢复

暂停其他 QA 客户端，确认没有新的负载写入，然后运行：

```sh
python3 tests/acceptance/worker_restart.py \
  --credentials /安全临时目录/qa-teacher.json \
  --report artifacts/acceptance/worker-restart.json
```

脚本创建新学生和短暂休眠的 Java 程序，等 API 进入已持久化 token 的 `running` 状态后，以 SIGKILL 中断 `codeclassroom-qa-worker-1` 并立即重新启动。它等待原租约到期后恢复，要求同一运行成功、输出正确，并用执行网关的只读任务计数确认没有重复派发。容器名必须包含 `qa`，避免误操作课堂服务。该实验验证 Worker 故障恢复，不等于执行网关失联和派发响应丢失也已验证。

增加 `--fault executor-pause --report artifacts/acceptance/executor-pause.json` 可验证另一种故障：已知 token 时暂停 QA 执行网关 15 秒，超过适配器 HTTP 读超时，然后恢复并核对同一任务完成。它不会改变 Java 或 Worker 任务期限，不能替代“派发请求已接受但响应丢失”的独立故障测试。
