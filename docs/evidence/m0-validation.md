# M0 本地验证记录

日期：2026-11-25（Asia/Shanghai）。本次只执行 M0，不部署、不发布、不调用真实模型、不接入学校系统。

此页保留 2026-11-25 初次验收快照。2026-11-26 已完成微信工具导入/编译/开发预览及部分模拟器调试，工具缺失已解决；最新状态见 `m0-devtools-2026-11-26.md` 与 TASKS.md。以下“尚未”均指初次验收时点。

## 已通过

- `scripts/bootstrap.sh` 中各工具对应的下载、校验、解压/安装步骤实际执行。独立 Node 24.22.3、pnpm 10.34.9、Python 3.12.16、uv 0.13.10 可运行。首次处理阶段使用逐条安装命令，脚本为这些步骤的可复现入口。
- 随后实际执行 `scripts/bootstrap.sh` 幂等复验成功；所有 shell 脚本 `bash -n` 与两个 Python 管理脚本语法检查通过。初次 uv 自动创建的用户 bin 快捷链接已精确移除，后续脚本使用 --no-bin，仅保留项目内运行时。
- `scripts/install-deps.sh`：uv sync --frozen、两端 pnpm install --frozen-lockfile 均通过，依赖锁文件未发生漂移。
- `scripts/build-postgres.sh` 对应官方源码构建步骤通过。已选择兼容 MacOSX15.4.sdk，数据库实际版本 17.12。
- `backend/.venv/bin/python scripts/db-local.py start`：真实实例就绪，监听 127.0.0.1:55432。
- `backend/.venv/bin/python scripts/db-local.py verify`：真实停止、重启后探针行存在，随后清除探针数据。
- `scripts/check.sh`：后端 6 项测试、设备适配器 6 项模拟测试全部通过，小程序 TypeScript 与资源构建、Vue 类型检查及 Vite 构建通过；后端测试未跳过 PostgreSQL 测试。
- 后端测试覆盖进程存活与数据库就绪分离、未配置/失败的数据库返回 503 且不返回凭据、三种生产 mock 组合被拒绝、真实 PostgreSQL 主版本和开发/测试双向跨库拒绝、真实数据库就绪返回 200。
- 启动 Uvicorn 后，实际 HTTP 请求 `/api/v1/health/live` 得到 `status=ok, stage=M0, environment=development, auth_mode=mock, llm_provider=mock, background_recording=false`；`/api/v1/health/ready` 返回 `status=ok, database=connected`，均为 200。
- `scripts/doctor.sh`：项目运行时与数据库就绪检查通过；开发者工具标记 PENDING PLATFORM。干净 zsh、bash source 后均可执行四项语言工具版本检查。
- `.env` 实际权限 0600；针对本次生成的口令和签名密钥扫描可见项目文件，未发现泄漏。`git check-ignore` 确认 .env、工具、数据库、虚拟环境、node_modules 和构建产物均已忽略。

完整检查输出：`m0-check.txt`、`m0-doctor.txt`。只保存版本、路径、测试与构建结果，不保存 DSN、令牌、精确位置或账号秘密。

## 尚未通过或未执行

- TASK-004：微信开发者工具没有确认可用安装；未完成项目导入；本项目 AppID、账号权限、位置能力、隐私后台配置缺少可核验证据。
- TASK-006：没有真实目标手机位置/常亮/亮度/音频验收记录；详情见 `device-capability.md`。
- Docker Compose：配置已准备，但本机没有 Docker 运行环境，未执行 Compose 启动；TASK-003 使用真实本地 PostgreSQL 替代路径完成。
- 全新机器冷启动、微信 WXML 工具编译、后台浏览器交互、手机 HTTPS 联通、真实微信登录、真实模型、双平台长时间跑步均未执行。
- 业务登录、跑步记录、权限体系、数据库迁移和 AI 分析属于后续任务，M0 不提供相应业务实现。

判定：TASK-001、TASK-002、TASK-003、TASK-005 完成；TASK-004、TASK-006 保持 BLOCKED。M0 未整体验收完成。

收尾状态：临时 HTTP 验证服务已停止；项目 PostgreSQL 仍在本机 55432 运行，数据保留。可按 README 启动后端，或执行 `backend/.venv/bin/python scripts/db-local.py stop` 停止数据库。
