# M0 环境与复现记录

初次核查日期：2026-11-25；更新日期：2026-11-26（Asia/Shanghai）。初次核查段保留当日安装状态，后续变化见下文。本文件记录本仓库实测结果；产品/开发报告 V1.0 中的“尚未实现”描述保留为规划时点快照，当前进度以 TASKS.md 为准。

## TASK-001 只读核查

- `git status --short`：初始仓库所有现有内容均未跟踪，包含 README、TASKS、ReferencePic、docs 和 output；没有重置、清理或创建提交。
- `uname -sm`：Darwin arm64；`sw_vers`：macOS 26.6.2，build 25G83。
- `/usr/bin/git --version`：2.50.1；`/usr/bin/python3 --version`：3.9.6，保持原安装。
- 初始 `command -v node npm pnpm corepack python3.12 uv docker psql pg_ctl initdb brew` 均未找到。初始 PATH 中仅系统 Python 可用。
- `rg --files /Applications/ChatGPT.app/Contents ...` 另找到应用捆绑 Node：`/Applications/ChatGPT.app/Contents/Resources/cua_node/bin/node`。后续开发使用项目独立 Node，不依赖这个副本。
- 检查 `/Applications`、`~/Applications`、`~/.local/bin`、`/usr/local/bin`、`/opt/homebrew`、`~/.nvm`、`~/.pyenv`，并使用 `mdfind` 搜索 Docker、Postgres、微信开发者工具与相关可执行文件：未在这些位置发现现成数据库或微信开发者工具。Spotlight 未返回匹配。此结论是“当前检查未发现”，不等于穷尽整台机器后证明未安装。
- `lsof -nP -iTCP:5432 -iTCP:8000 -iTCP:5173 -sTCP:LISTEN` 初始未发现监听；项目数据库另用 55432，避免默认数据库端口。
- 原始 ReferencePic、output 和两份设计报告未修改。开发说明仅更新 README、TASKS，并新增实现和证据文件。

## 已安装的独立工具

所有下列项目路径均相对 `/Users/erjiuba/Documents/ChatGPT/RunningSystem`，`scripts/doctor.sh` 输出工具绝对路径。发行包与缓存位于忽略的 `.tools/`。

- Node 24.22.3：`.tools/node-v24.22.3-darwin-arm64/bin/node`，包含 npm 11.19.1；版本声明为 `.node-version`。
- pnpm 10.34.9：`.tools/pnpm/node_modules/.bin/pnpm`，已执行实际版本检查、安装、测试和构建；两个 package.json 均声明 packageManager。
- uv 0.13.10：`.tools/uv-aarch64-apple-darwin/uv`。
- Python 3.12.16：`.tools/python/cpython-3.12.16-macos-aarch64-none/bin/python3.12`；版本声明为 `.python-version`，后端虚拟环境为 `backend/.venv`。
- PostgreSQL 17.12：`.tools/postgres/bin/{postgres,psql,pg_ctl,initdb,pg_isready}`，源码独立编译，没有覆盖系统数据库。
- Apple clang 21.0.0、make 3.81 来自现成 Command Line Tools。默认 MacOSX27.0.sdk 触发链接器 `unknown architecture arm64e.x1-macos`；使用已经安装的 MacOSX15.4.sdk 后编译通过。`scripts/build-postgres.sh` 固定此选择，可用 RUNNING_PG_SDK 指向兼容 SDK。

新建干净 zsh 和 bash，手动 `source scripts/env.sh` 后，四项语言/包管理器版本检查均通过。不会修改 shell 启动文件；每个新终端需要 source 一次。项目挪动后需要重新创建后端虚拟环境并重建本地 PostgreSQL 二进制，避免绝对路径残留。

## 官方来源与校验

- [Node 官方下载](https://nodejs.org/en/download)：固定 Node 24 LTS 分支的 24.22.3，不随官网默认主版本升级。tar.gz 的 SHA256：`ff6e17d4874b76d272212b908cc020d6e815fba5a6c7eaaa06add725840307fd`，与官方 SHASUMS256 一致。
- [uv 官方安装说明](https://docs.astral.sh/uv/getting-started/installation/)与 [uv 0.13.10 发布](https://github.com/astral-sh/uv/releases/tag/0.13.10)：直接解压发行包，没有运行远程安装脚本。SHA256：`e419bf07533bdbf48795fc793601c834dd79db57a8c49ce8e25cfe3a8639958d`。
- Python 由 uv 管理的独立 CPython 发行包安装，复现用 `uv python install --no-bin 3.12.16`；系统 Python 不变。
- pnpm 从 npm 官方注册表安装固定 10.34.9 到项目 `.tools/pnpm`，不使用全局 npm 安装。
- [PostgreSQL 官方源码目录](https://ftp.postgresql.org/pub/source/v17.12/)：源码包 SHA256 为 `9cf136a703d8ee2f83465c43be4e9e8e7930c82b0bfba13be7e2537be769ac55`。仅供本地开发的编译关闭 ICU、readline、zlib，未启用 TLS，只监听 loopback；不作为生产部署方案。
- [PostgreSQL 官方容器说明](https://hub.docker.com/_/postgres)：提供 `postgres:17.12-bookworm` Compose 备选；本机未安装 Docker，因此容器启动路径未实测。
- [微信官方 TypeScript 类型](https://github.com/wechat-miniprogram/api-typings)：锁定实际安装的 miniprogram-api-typings 5.3.1。

依赖精确解析结果分别保存在 `backend/uv.lock`、`miniprogram/pnpm-lock.yaml`、`admin/pnpm-lock.yaml`。本次后端主要版本为 FastAPI 0.165.0、Uvicorn 0.54.0、Pydantic Settings 2.16.3、psycopg 3.3.9；管理端为 Vue 3.5.46、Vite 7.3.8、TypeScript 5.9.3。

## 首次复现

```bash
scripts/bootstrap.sh
source scripts/env.sh
scripts/install-deps.sh
python3 scripts/init-env.py
scripts/build-postgres.sh
backend/.venv/bin/python scripts/db-local.py start
scripts/doctor.sh
scripts/check.sh
```

`bootstrap.sh` 和源码构建脚本目前支持 macOS arm64。需要可用网络与 CLT；不会下载或执行未经审查的安装脚本。当前受限 shell 内代理 `127.0.0.1:7890` 初次访问失败，获得工具执行批准后的联网请求成功；复现时应确保终端网络/代理可用，不把网络错误归因于工具未安装。

已在现有安装上执行 `scripts/install-deps.sh`：uv 与两个 pnpm 均使用 frozen 锁文件成功；这验证了锁文件同步与本机安装，尚未做另一台干净机器的完整冷启动复现。pnpm 默认拦截 esbuild 生命周期脚本；当前平台的预编译依赖使两端构建及 Vitest 均能成功，无需放开任意安装脚本。

## 隔离数据库与本机配置

`scripts/init-env.py` 仅在 `.env` 不存在时创建，生成随机开发口令与签名密钥，权限为 0600，不输出内容。`.env`、缓存、虚拟环境和数据库文件均被忽略。

实际验证采用本地 PostgreSQL 替代 Docker：数据目录 `.local/postgres`，服务仅监听 `127.0.0.1:55432`；Unix socket 位于 `.local`。角色 running_owner 仅用于本地初始化，应用使用 running_dev；测试使用 running_test。两个数据库同名对应独立角色，均撤销 PUBLIC CONNECT，双向跨库连接被拒绝。未复用其他项目数据。

```bash
backend/.venv/bin/python scripts/db-local.py start
backend/.venv/bin/python scripts/db-local.py verify
backend/.venv/bin/python scripts/db-local.py stop
```

`verify` 在 running_test 写入带唯一标识的探针行，真实停止并重启项目数据库，核对行仍存在，再清除该行；不是 SQLite、模拟数据库或仅检查配置文件。探针表可以保留用于复验。停止不会删除数据。不要同时启动本地实例和 Compose 到相同端口。

如以后使用 Docker，在根目录执行：

```bash
docker compose --env-file .env -f infra/compose.yaml up -d db
docker compose --env-file .env -f infra/compose.yaml stop db
```

Compose 有独立项目名、持久卷、健康检查、开发/测试库初始化与不同口令；首次初始化之后更改 .env 不会自动改数据库角色口令。无需删除任何既有卷；需要新环境时先另定项目名和端口。Compose 路径仍待有 Docker 的环境实测。

## 当前验收边界

语言运行时、真实数据库持久化/库隔离、后端 HTTP 健康接口、小程序 TS 构建、管理端构建和适配器模拟测试已通过。证据在 `docs/evidence/m0-check.txt`、`docs/evidence/m0-doctor.txt` 和 `docs/evidence/m0-validation.md`。

2026-11-26 用户安装的微信开发者工具已在 `/Applications/wechatwebdevtools.app` 核验，版本 2.02.2609250 Stable。RunningSystem 已导入、编译、显示能力页并生成开发预览。测试号位置授权实际返回隐私声明错误 112；模拟器屏幕/音频及生命周期回放结果见 `docs/evidence/m0-devtools-2026-11-26.md`，本轮统一检查输出为 `docs/evidence/m0-check-2026-11-26.txt`。

账号位置能力、隐私后台配置、真实登录、HTTPS 手机访问、真实模型和真机屏幕/位置/声音尚未验收。M0 尚未整体完成；下一步按 `docs/platform-readiness.md` 和 `docs/evidence/device-capability.md` 补证据。

## M1 增量（2026-11-26）

用户允许暂缓位置授权后，已实施 M1 服务端与回放。后端项目版本 0.1.0，原锁定依赖未新增，uv.lock 已同步元数据。开发库已通过 `alembic upgrade head` 升级到 m1_immutable，并运行明确的 demo seed；不是服务启动时自动建表。

当前后端仅监听 127.0.0.1:8000，数据库 127.0.0.1:55432。`scripts/check.sh` 通过 56 项后端测试和 13 项小程序测试；`scripts/replay-m1.py` 完成真实 HTTP 回放。测试仅在 running_test 中临时创建/清理随机 schema，不删除整个测试库，开发资料不受影响。

首次 M1 运行顺序为：数据库启动 → backend 内 `uv run --frozen alembic upgrade head` → `uv run --frozen python -m app.seed` → 启动 Uvicorn。seed 管理员口令保存在 `.local/demo-admin-password`，0600，不输出。使用与验收见 `docs/api-contract.md`、`docs/evidence/m1-validation.md`。

微信工具最初因默认合法域名校验拦截本机 HTTP。2026-11-26 用户明确同意后，仅 RunningSystem 当前项目启用本地“不校验合法域名、TLS 版本及 HTTPS 证书”；私有配置 urlCheck=false，共享配置仍 true，私有文件被 Git 忽略。重新编译后实际工具内回放通过，显示 200 米、一圈、40 秒、单次计入和热度 0；手机和生产仍需正式 HTTPS 及账号能力验证。
