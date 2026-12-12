# 部署与运维

第一版包含 PostgreSQL、迁移任务、API、Worker、Nginx 和执行网关。默认基础配置关闭执行，`compose.sandbox.yaml` 增加真实 Java 17 执行；`deploy/scripts/local-up.py` 构建、启动、实探后开启。

## 本地课堂

```sh
python3 deploy/scripts/local-up.py
docker compose ps
curl --fail http://localhost:8080/api/health
```

首次安装生成 `.env`（权限 0600），以后保留数据库密码和执行器密钥。发现已有项目数据卷而 `.env` 缺失时脚本拒绝猜测密码。已有安装更新无需重建教师或学生，不执行 `down -v`。当前课堂 `.env` 的 `POSTGRES_IMAGE` 固定为已验证的原 PostgreSQL 镜像 ID，避免共享 Docker 中可变标签被其他构建替换；更新数据库镜像应单独安排备份和验证。

`.env` 的 `COMPOSE_FILE=compose.yaml:compose.sandbox.yaml` 使日常 `docker compose` 使用完整配置。部署脚本先将运行开关设为关闭，通过真实隔离探针后再启用。更新前备份数据库；有正在运行的课堂任务时选择课间更新。

执行镜像由 Temurin Java 17 的固定官方镜像摘要构建，部署时将最终本地 image ID 固定到 `SANDBOX_IMAGE`。API、Worker 与网关核对完整执行策略，旧任务不能用另一份镜像或限制悄悄执行。

### 内网学生入口

默认 `HTTP_BIND=127.0.0.1`。仅在可控课堂内网，将 `.env` 改为：

```dotenv
HTTP_BIND=0.0.0.0
HTTP_PORT=8080
ALLOWED_ORIGINS=http://localhost:8080,http://127.0.0.1:8080,http://实际内网IP:8080
```

重新部署后学生访问 `http://实际内网IP:8080`。IP 变化需更新来源白名单。服务器须保持开机、Docker 正在运行，网络需允许学生访问该端口。普通内网 HTTP 不提供传输加密，完整离线刷新缓存需要 HTTPS 或 localhost；正式课堂服务器应使用 HTTPS。

## 执行隔离与边界

业务 API/Worker 不安装 JDK，不直接执行学生代码。可信网关通过专用内部网络接收已认证请求，持有 Docker 控制权限；学生容器从不获得 Docker socket、主机目录、数据库、认证密钥或业务网络。

每次编译运行建立全新容器，UID 10001、`network=none`、只读根文件系统、删除全部 capabilities、`no-new-privileges`、Docker 默认 seccomp。设置 512 MiB 内存及相同 swap 上限、64 个进程/线程、1 CPU 速率，工作目录 128 MiB 和临时目录 32 MiB。每阶段检查整个 cgroup 的 CPU 累计量，编译墙钟 15 秒、运行 CPU 2 秒/墙钟 5 秒，stdout/stderr 各 32 KiB。禁止符号链接和用户执行脚本；使用参数列表调用 javac/java。

监督器关闭 dumpable 防止学生经 `/proc` 文件描述符绕过输出限制。结束后网关确认容器删除才释放任务槽；Docker 清理状态未知时保留占位并重试。网关重启先清理自己标记的旧沙箱，对不确定旧任务返回平台错误，不重复执行。

此部署面向可信班级的本地/内网试用。容器共享执行主机内核，边界探针不等于完整安全审计。对公网或敌对代码应将执行网关及 Docker Engine 放在独立可重建 Linux 主机/VM，限制网关访问业务网和云元数据，维护内核/镜像安全更新。不要把网关端口、Docker socket 或数据库发布到公网。[Docker 安全说明](https://docs.docker.com/engine/security/)、[资源限制说明](https://docs.docker.com/engine/containers/resource_constraints/)。

## 稳定服务器与 HTTPS

当前本机部署不自动创建云主机、域名或证书。服务器部署需准备稳定 Linux 主机和 HTTPS 反向代理，转发到本机回环入口。在 `.env` 设置 `HTTP_BIND=127.0.0.1`、`PUBLIC_ORIGIN=https://课堂域名`，使用：

```sh
docker compose -f compose.yaml -f compose.sandbox.yaml -f compose.production.yaml up -d --no-build --wait
```

生产配置强制 Secure Cookie 与 HTTPS 来源。执行网关应按前述边界迁至独立执行环境；本地 socket overlay 不能直接当公网隔离方案。另有 Judge0 适配器，可在独立、已核验的 Linux 执行环境使用基础 Compose 配置接入（`RUNNER_MODE=judge0`、URL、认证 token、固定 image digest 和实测 Java17 工具链）。Judge0 仍须核查安全公告、禁用网络及允许重新开启网络选项，并验证所有资源限制；仅设置 verified 开关不能证明安全。

### 当前选择：ten-cloud 同机云部署

本次用户选择在 `ssh ten-cloud` 对应服务器上同机部署 PostgreSQL、API、Worker、前端和完整 Java 执行功能。该方案保留执行容器的断网和资源限制，但执行网关与业务容器使用同一个 Docker Engine、共享宿主机内核；它不具备独立执行 VM 的故障和安全隔离边界。前述独立执行环境建议仍然适用于公网敌对代码场景。

宿主机 Caddy 接收 `https://codeclassroom.mj-cjm.com`，转发到 `127.0.0.1:8080`。前端容器内的 Nginx 继续转发 `/api/` 到业务 API。域名解析到云服务器，公网仅开放所需的 HTTP/HTTPS 入口；数据库、API、执行网关和 Docker 控制接口均不发布公网端口。

服务器目录约定如下：

- `/opt/codeclassroom/releases/<version>`：每个版本的部署文件。
- `/opt/codeclassroom/current`：指向当前版本目录的符号链接。
- `/opt/codeclassroom/.env`：持久配置，权限 0600，更新版本时保留。
- `/opt/codeclassroom/backups`：人工数据库备份及恢复核验材料。

使用 `compose.yaml`、`compose.sandbox.yaml`、`compose.production.yaml`、`compose.cloud.yaml` 四份配置，按此顺序合并。持久配置的 `COMPOSE_FILE` 也应包含这四份文件，并固定 `COMPOSE_PROJECT_NAME=codeclassroom`，使切换发布目录仍使用原项目的数据卷。`deploy/cloud.env.example` 可作为不含密钥的配置模板。

云配置将 Worker 和执行网关并发均设为 8，并为全部服务设置内存、进程数和日志轮转限制。每个 Java 沙箱仍受单任务 CPU、内存、进程和时间限制；8 路并发会增加宿主机资源压力，应结合实际课堂负载观察。`DOCKER_SOCKET_GID` 必须取 Linux 服务器上 `stat -c '%g' /var/run/docker.sock` 的实际值，不能沿用本地 Docker Desktop 的组号。`PUBLIC_ORIGIN=https://codeclassroom.mj-cjm.com`、回环 HTTP 绑定、生产 Secure Cookie 和精确 HTTPS 来源由配置共同生效。业务镜像使用已导入的版本标签，`SANDBOX_IMAGE` 固定为目标服务器上实际加载的 Sandbox image ID，PostgreSQL 镜像也应固定为已验证的目标架构版本。

在云服务器上启动或更新时使用已构建的版本镜像：

```sh
cd /opt/codeclassroom/current
docker compose --env-file /opt/codeclassroom/.env -f compose.yaml -f compose.sandbox.yaml -f compose.production.yaml -f compose.cloud.yaml up -d --no-build --wait
```

云服务器更新不要运行 `deploy/scripts/local-up.py`；它面向本地课堂，会重新构建镜像并将 `COMPOSE_FILE` 重置为两份本地配置。首次启用或更换执行环境时先保持 `RUNNER_VERIFIED=false`，在目标服务器执行真实隔离探针并核对运行策略后再启用。健康检查、配置开关和容器启动成功不等于完整部署验收；实际结果单独记录。

### 云数据迁移、更新与回滚

现有本地课堂的数据卷、原 `.env` 和镜像须保留。首次迁移通过 PostgreSQL 逻辑备份与恢复复制业务数据，不复制运行中的裸数据库目录，不执行本地 `down -v`，不重新创建已有教师或学生，不设置统一默认密码。迁移前暂停新写入并排空执行任务，以保留账号、代码、不可变提交、评分和反馈的一致快照；恢复后核对业务数据及 Alembic 版本。迁移后的云端与本地是两套数据，不应同时接收同一课堂的新写入。

每次云端更新先暂停新写入并排空任务，保存当前版本、镜像 ID 和受保护配置，再人工备份。每次备份使用新的文件名，脚本会拒绝覆盖已有备份：

```sh
cd /opt/codeclassroom/current
CODECLASSROOM_ENV_FILE=/opt/codeclassroom/.env sh deploy/scripts/backup.sh /opt/codeclassroom/backups/classroom-before-update.dump
CODECLASSROOM_ENV_FILE=/opt/codeclassroom/.env sh deploy/scripts/restore-check.sh /opt/codeclassroom/backups/classroom-before-update.dump classroom_restore_before_update
python3 deploy/scripts/verify-restore.py classroom_restore_before_update --env-file /opt/codeclassroom/.env
```

恢复核验使用新建的 `classroom_restore_*` 数据库，不覆盖业务库。核验通过后再导入新镜像、更新对应镜像引用、切换 `current` 并执行四份配置的 `up --no-build --wait`，随后检查 HTTPS 登录、教学数据、保存和真实执行功能。以上命令是操作步骤，不代表已执行或已通过。

回滚前再次停止写入并保存故障时数据库备份。若数据库结构与旧版本兼容，可恢复旧镜像引用和 `current` 指向后启动旧版；如果新版本已执行数据库迁移，不得只切换代码或盲目执行 Alembic downgrade。须先确认兼容性，必要时将更新前备份恢复到受控的新数据库、完成核验，再切换业务连接。恢复旧备份会舍弃备份之后的写入，应在恢复前明确处理这些数据。回滚过程中保留数据卷、备份、旧发布目录和镜像。

## 账号维护

```sh
docker compose exec api python -m app.cli create-teacher teacher --name '任课教师'
docker compose exec api env -u INITIAL_PASSWORD python -m app.cli reset-password 学生账号
docker compose exec api python -m app.cli disable-user 账号
docker compose exec api python -m app.cli cleanup-runs
```

教师创建和密码重置按终端提示由运维亲自输入，不把密码放在命令行、聊天或日志。重置撤销旧会话、要求首次改密，保留教学数据；停用也撤销会话。普通运行超过30天可清理，正式提交及判题结果保留。

## 数据备份和恢复验证

```sh
sh deploy/scripts/backup.sh backups/课堂备份.dump
sh deploy/scripts/restore-check.sh backups/课堂备份.dump classroom_restore_verify
python3 deploy/scripts/verify-restore.py classroom_restore_verify --env-file .env
```

恢复脚本仅允许以 `classroom_restore_` 开头的新库，拒绝覆盖已有库。核对12张业务表（含课堂资料、打开记录、案例练习关联）及 Alembic 版本的全部行内容；不打印代码、密码哈希和反馈，只打印行数与一致性。确认结束后可由运维删除这个验证库，不能删除 `classroom`。保管数据库备份与原 `.env`；定期备份策略由部署者安排。

## 隔离 QA 与复验

测试使用独立 `COMPOSE_PROJECT_NAME=codeclassroom-qa`、8081、专用数据库卷和随机教师/学生；不写入真实班级。仅测试配置 `compose.test.yaml` 发布回环数据库端口，不能用于公网。

- 后端设置 `TEST_DATABASE_URL`，各用例创建随机 schema，不接触业务 public schema。
- 前端 `npm test`、`npm run build`。
- 浏览器 `E2E_COMPOSE_ENV_FILE=/tmp/codeclassroom-qa.env E2E_BASE_URL=http://127.0.0.1:8081 E2E_RUNNER_ENABLED=true npm run test:e2e`。
- 实际 API、资源、40人负载和 Worker 故障演练见 [tests/acceptance/README.md](../tests/acceptance/README.md)。

具体已完成结果及限制见 [验收记录](acceptance.md)。

## V2.2 作业管理迁移

从 d6f2c0a8b7e1 升级至 e71b49cd2102 时，保持 API 和 Worker 停写。用旧版校验脚本核对旧库与升级前的恢复库，随后运行新版 migrate。启动新版 API 前执行以下命令，将恢复库名替换为实际名称。

```sh
python3 deploy/scripts/verify-v22.py classroom_restore_before_update classroom --env-file /opt/codeclassroom/.env
```

该命令比较所有原有业务字段，另查新增字段初始值、空的更正记录表和迁移版本。只适用于首次迁移、还没有业务写入的时间窗口。日常恢复演练使用新版 verify-restore.py，覆盖完整的更正记录。遇到异常时保留备份与恢复库，回退应用镜像并核对原因。已产生新版数据时请勿降级删除列或覆盖生产库。
