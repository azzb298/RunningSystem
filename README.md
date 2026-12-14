# SportRun 跨校园跑步智能助手

开发前请先读[项目记忆与当前进度](PROJECT_MEMORY.md)和[项目约束](agents.md)。

## 默认运行入口与 2026-12-07 阶段记录

更新于2026-12-07。当前默认版本为`RELEASE_STAGE=free_run`，已在原项目上完成账号／课程权限基础、自由跑记录与补传、系统有效性、月度历史和概况。后续任务、计划、AI、养成和学校头图配置保留扩展入口，默认不开放。下方2026-11-29的研究路线与功能描述保留为历史背景，不代表当前版本全部开放，也不覆盖最新开题报告和设计文档。

- [宠物接口雏形与启用方式](docs/pet-prototype.md)：可选开发模块，有效自由跑掉蛋／能量及成长逻辑已接入，首页悬浮胶囊、养成面板和图鉴已接入，真机视觉待验收。
- [本机启动与试用](docs/ab-run-guide.md)
- [A/B阶段实施与验收](docs/design/04-A至B阶段实施与验收.md)
- [当前开发任务状态](docs/design/03-开发任务拆分.md)
- [完整检查日志](docs/evidence/ab-check.txt)、[真实HTTP回放](docs/evidence/ab-http-replay.json)、[迁移证据](docs/evidence/ab-migration.json)

本机闭环通过不代表真实微信登录或手机定位通过；锁屏持续记录关闭。A/B版本不需要模型服务和AI worker。旧人工改分POST接口已停用，后续管理标记将独立实现且不改变结算。


定位更新：2026-11-29。产品统一命名 SportRun，工程目录仍为 RunningSystem。毕业设计重点是在已有跑步小程序中嵌入基于生成式模型的智能助手，研究领域微调、个人计划生成、跑前调整、跑中播报和跑后总结。已有记录、学校与后台作为接入基础。

## 每日签（core 阶段）

`GET /api/v1/me/daily-fortune?venue_id=<可选 UUID>`，仅 core 阶段开放（其他阶段返回 409 `MODULE_NOT_ENABLED`），需要登录。只读，不修改任何计划、结算或旧抽签接口。

- 响应字段固定：`business_date`（上海日期）、`as_of`（UTC ISO）、`weather`、`air_quality`、`goals`、`venue`、`advice`。
- `weather` / `air_quality`：`{status: available|expired|unavailable, source, observed_at, expires_at, text}`；不可用时 `text` 为 `null`，任一来源异常只影响自身。
- `goals`：`{status, as_of, items:[{name, target}]}`，仅本人当日正式未完成训练项。
- `venue`：`{status: available|unselected|unavailable, as_of, name, opening_status, is_demo}`；未选场地为 `unselected`，不虚构默认场馆。
- `advice`：`{status, as_of, text}`，基于场地与目标的中文事实建议，不调用大模型、不自动执行操作。

服务端可选配置（仅服务端读取，不暴露给客户端）：`DAILY_FORTUNE_WEATHER_URL`、`DAILY_FORTUNE_AIR_QUALITY_URL`（必须为 HTTPS 网关地址，未配置不发起外部请求）与 `DAILY_FORTUNE_TIMEOUT_SECONDS`。网关约定返回 `text`、`source`、`observed_at`、`expires_at`（ISO 带时区）。仅透传 `venue_id`，不发送身份或密钥；不跟随重定向、不使用环境代理、限制响应大小，超时或异常一律降级为 `unavailable`。

## 功能组织与三种模式

整体包括用户与资料、跑步功能、智能助手、管理与保障。跑步功能下保留三种模式：

- 自由跑：只记录运动，不设训练计划；可开启公里、配速及鼓励播报，跑后查看本次总结。
- 校园计划：由各校园管理员在后台发布到该校园学生端，学生选择发布版本执行。智能助手读取和解释任务、反馈进度及完成情况，不能改写校园计划。
- 个人计划：包含个人目标、长期阶段安排和每日任务；智能助手提供问答、生成与日常修订，经用户确认后保存。

智能助手按跑前、跑中、跑后三个环节组织服务，读取所选模式及其任务来源。长期计划属于个人计划，跑前调整和跑后次日建议也是该计划的修订过程。自由跑不会因一次记录自动生成计划，校园任务变化由管理员发布。

## 个人计划流程

登录并关联学校、填写身高体重与跑步基础 → 在个人计划点击生成计划 → 选择健身（保持身材/减肥）或备考（短跑/长跑）→ 补充时间、项目与目标 → 智能助手生成长期安排 → 用户确认 → 跑前调整、跑中指导、跑后总结与次日建议。

长期目标与每日任务分开保存。每日总结可影响执行安排，目标变化由用户另行确认并形成新版本。跨校园通过学校、场地和学校要求参与适配，校园计划仍按发布学校与学生权限筛选。

## 生成、微调与知识库

用户要求真实参数微调。模型优先考虑 DeepSeek 系列，推理 API 与训练通道分别核实；无适用托管通道时，对许可与算力适配的开源蒸馏模型进行 LoRA/QLoRA 监督微调，再提供推理 API。

目前没有现成的专门训练集，数据库代码和 DEMO 记录不能替代指令样本。先建设数据、审核来源、去标识并分组划分集合，再训练和独立评价。知识按来源、适用条件和版本管理，输出经过结构、数值、模式和个人目标一致性检查。

## 语音与风险提示

每公里完成时播报距离、鼓励及上一公里配速，结合有效分段与当前计划提供建议。自由跑以数据反馈为主；恢复段不催速，短跑按距离或组次提醒。不设置疲劳识别任务。数据不足或用户报告不适时停止提速建议；模型失败回退本地提醒。

步数步频与同步位移用于估计单步长度、分析疑似骑行；后台比较重叠会话的轨迹、变速、启停和步频，提示多手机代跑风险。两类能力均待实现，通过结伴跑等对照检查误报并人工复核，保留原记录。

## 当前实现与后续目标

现有代码定义 free/custom/campus 三种模式，含个人计划、校园计划创建/发布与按学校查询，以及 M2 记录、补传和候选式助手原型。历史验证见 [M2 记录](docs/evidence/m2-validation.md)，本文更新未重新运行代码测试。

生成式长期安排、参数微调、知识检索、模式关联语音与风险分析仍待实现；真实微信、模型及双平台试跑另行验收。前台常亮防误触复用，锁屏持续记录默认关闭。

## 文档与任务入口

- [产品报告](docs/产品报告.md)：四部分功能组织、三种模式和验收。
- [开发报告](docs/开发报告.md)：智能助手接入、数据、微调及实验。
- [智能助手详细设计](docs/agent-design.md)：模式、计划、拟新增接口与风险规则。
- [任务清单](TASKS.md)：原 TASK-001–044 保留历史记录；新增研究见 TASK-045–058。
- `docs/archive/` 保留 V1.0 报告，原 `output/` V1.0 Word 为历史快照。

目标交付日期：2027-03-31。此次仅调整研究文档，工程目录、接口标识和代码中的既有名称保持原状。

## 启动本机开发环境

当前运行时安装脚本支持 macOS arm64。首次需要网络、现有 Command Line Tools，以及可编译的 SDK；不覆盖系统 Python，不复用其他项目数据库。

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

已完成安装的本机后续只需 `source scripts/env.sh`、启动数据库后执行检查。每个新终端均需 source；不修改用户 shell 配置。数据库只监听本机 55432，独立数据位于忽略的 `.local/postgres`；`.env` 由脚本生成随机开发口令并保护为 0600，已有文件不覆盖。

启动后端（新终端，项目根目录）：

```bash
source scripts/env.sh
cd backend
uv run --frozen uvicorn app.main:app --host 127.0.0.1 --port 8000
```

访问 `http://127.0.0.1:8000/api/v1/health/live` 检查服务存活，`/api/v1/health/ready` 验证真实数据库连接。开发环境明确标记 mock；未配置数据库时存活接口仍可用，就绪接口返回 503。生产模式拒绝 mock 配置；身份接口的真实微信路径仍待外部凭据验证。

第一次运行 M1 前，在后端目录执行以下命令；后续启动不自动重建数据库：

```bash
uv run --frozen alembic upgrade head
uv run --frozen python -m app.seed
```

seed 只允许非生产 mock 环境，创建标记 demo 的虚构校园与场地。管理员用户名 `demo-school-a`，随机口令只保存在忽略的 `.local/demo-admin-password`（0600），不会打印或写入 Git。重复 seed 保留已有数据。真实微信登录入口已提供，但尚未完成真实凭据验收。接口文档可访问后端 `/docs`。

分析 worker 需在另一终端启动，运动结果先保存，分析任务另行处理：

```bash
source scripts/env.sh
cd backend
uv run --frozen python -m app.worker
```

启动管理端（另一终端，项目根目录）：

```bash
source scripts/env.sh
cd admin
pnpm dev
```

在 `http://localhost:5173` 打开管理后台。账号 `demo-school-a`，当前口令保存在忽略的 `.local/demo-admin-password`；用户指定的口令已更新，本文不展示。参见 [M2 操作说明](docs/m2-guide.md)。

构建小程序：

```bash
source scripts/env.sh
cd miniprogram
pnpm build
```

使用微信开发者工具导入 `miniprogram/`，项目名 RunningSystem，配置指向构建后的 `dist/`。当前使用开发者工具测试号，已实际编译并生成开发预览二维码；工具“基本信息”可核查账号类型。位置授权返回错误码 112，需要补齐账号后台的位置信息隐私声明及相应能力，按[平台清单](docs/platform-readiness.md)处理。独立屏幕和音频按钮可在位置未授权时调试；工具成功回调不代表真机通过。

默认进入跑步首页，两个 Tab 为跑步/我的；先登录选择 DEMO 学校，可使用明确标记的 200 米开发回放。M1 调试页移至“我的 → 语音与设置 → M1 协议回放”。点击“运行 M1 服务端回放”，通过本机 API 回放约 200 米、40 秒、完整一圈，包含乱序/重复上传、缺尾点结束、补传和幂等计入。本页不调用手机定位。用户已确认仅本项目启用开发工具的本地网络调试；`project.private.config.json` 中 urlCheck=false，文件被 Git 忽略，共享 `project.config.json` 仍为 true。工具内回放已实际通过，手机和生产仍需正式 HTTPS 与账号验收。

也可以从根目录执行真实 HTTP 回放（需先启动服务）：

```bash
backend/.venv/bin/python scripts/replay-m1.py
scripts/export-openapi.sh
```

结果分别写入 `docs/evidence/m1-http-replay.json` 和 `docs/openapi.json`，不输出令牌或口令。共享样本为 `tests/fixtures/m1-replay.json`，小程序测试/构建会从它生成忽略的 TS 常量。

数据库停止与重启验证：

```bash
backend/.venv/bin/python scripts/db-local.py verify
backend/.venv/bin/python scripts/db-local.py stop
```

Docker 用户可使用 `infra/compose.yaml` 替代本地实例，详见[环境说明](docs/environment.md)；本机 Compose 路径尚未实测，勿与本地实例同时占用 55432。

补齐 M0 所需信息见[平台准备](docs/platform-readiness.md)和[真机检测步骤](docs/evidence/device-capability.md)。原始报告保留为 V1.0 规划快照，开发进度以 TASKS.md 为准。

运行说明基于2026年11月27日记录；需求文档更新于2026年11月29日。

## DEV-E02 长期计划生成与确认调整（任务 C：小程序界面）

以下为 E02 补充说明，历史章节保持原状。后端与页面均由 DeepSeek 编写，Codex 独立复核；默认配置不开放本功能。

- 个人计划页（S08）：计划名称、长期目标、开始/结束日期、逐个选择的可用训练日期（日期选择器、手动输入或“全部日期均可”）、可选的显式休息日、单次距离上限（米）、单次时长上限（分钟，提交时换算为整数秒）、最多连续训练天数，以及“区间内每天都安排”开关。进入页面时**开始日期默认为今天**（允许选今天），**结束日期、可用训练日期、单次距离上限、单次时长上限与最多连续训练天数在用户明确选择/填写前保持空白**，不预填假设值；系统不预设 7/14 天周期或训练强度。“全部日期均可”只填充你已选择的起止区间（跳过你标记的休息日），不会替你选结束日期。客户端先校验真实日历日期（拒绝 2026-02-30 等不存在日期）、区间不超过 366 天、单位与正数上限；越界或无效的非空可用日期会明确提示“必须在起止区间内”。服务端再次权威校验。
- 生成与调整都只提交持久化任务（HTTP 202），页面不等待模型：显示排队中／生成中／待你确认／生成失败（含安全原因）／已接受／已拒绝，支持显式“刷新全部任务”与有界轮询：每个任务最多自动 GET 状态 30 次（计数与计时器句柄分开保存），到达上限后停止自动刷新并提示手动刷新；页面隐藏或卸载会清理计时器，隐藏期间返回的响应不会重启轮询或覆盖视图，返回页面时按服务器状态恢复。刷新页面或换设备后从服务端任务列表（全状态、分页、仅本人）恢复首屏：恢复时只自动读取第一页，**更早的任务（超过一页，含仍在排队的任务）通过“加载更早的任务”按钮按需翻页**；若本机记住的关注任务不在第一页，会直接按 ID 读取一次该任务，因此早于 100 条的未完成任务仍可找回，同时不进行无界自动抓取。不假设任务创建时已有 `plan_id`；隐藏/卸载后返回不会因未完成响应重启轮询。
- 待确认卡片展示生成时保存的基底版本（`input_snapshot.base_content_version` / `base_schedule_version`）、**完整建议日程（含未变更日期）**、逐日变更前后目标、理由、缺少证据提示；后端 `before.items` 中 `completed` 为真的已完成项单列为“已完成历史（保留，不重排）”，绝不显示为“不再安排”。引用只展示 `result.citations` 中模型实际使用的 chunk，并按 ID 在 `citations` 检索快照中取来源、版本、正文与纯文本 URL（仅作数据显示，不执行其中任何内容）；为空时明确提示无证据。未使用的检索命中不显示为“依据”。
- 接受/拒绝都需明确弹窗。新计划草稿走 `POST /me/personal-plans/{id}/confirm`（携带 `draft_version_id`）；调整接受/拒绝携带生成时保存的基底版本。409 版本冲突时提示刷新并重新生成，同时刷新计划与任务，绝不自动用最新版本盲目重提。拒绝只关闭建议，不改动计划内容；本地也不修改计划项，统一刷新服务端状态（冲突后的刷新即使失败也保留原冲突提示）。相同输入重试复用 `request_key`（人工草稿与 AI 生成各用独立缓存槽，交错请求不会串用键），输入变化才生成新键；接受与拒绝共用忙碌锁互斥，网络失败不会丢失已有计划视图。存在多份正式计划时必须显式选择要调整的计划（不会默认取第一份），提交所选计划当前的内容/日程版本并保留“加载更多”。
- 拒绝或失败的任务对应的 AI 草稿在版本列表中不显示通用“确认此草稿”按钮；人工草稿的原有确认流程（`/me/personal-plans/{id}/versions/{version}:confirm`，使用草稿基底版本）保持不变。`plan_generation` 关闭时 AI 控件隐藏，人工草稿与正式计划照常使用。
- 结果页（S05）：只有已完成、服务端有效且非合成回放（`snapshot.recording_source != "replay"`）的记录显示感受反馈（`run_feedback` 或旧 `assistant` 任一开启）；核心模式保存感受后**不**调用旧的 `/analysis`，旧 `assistant` 通道保留原有分析行为（仅在该开关开启且记录有效时自动读取/请求分析）。“据此调整个人计划”只在本次感受**已成功保存**后出现，并跳转 S08 携带本次 `run_id` 与已保存的感受；计划页选择现有正式计划、采集其当前内容/日程版本并提交 `feedback_run_id`。未保存或保存失败时不跳转；无效、未完成、回放记录不显示反馈与 AI 入口；能力关闭时隐藏入口（失败即关闭）。感受保存失败只影响建议，不改动记录、奖励或运行状态。

相关接口（`/api/v1`，真实契约以代码/OpenAPI 为准）：

- `POST /me/personal-plans:generate` → 202 `{job_id, state, plan_id}`
- `POST /me/personal-plans/{id}/adjustments` → 202
- `GET /me/assistant-jobs/{job_id}`；`GET /me/assistant-jobs?limit&offset`（本人全部状态、分页）
- `POST /me/personal-plans/{id}/confirm`（初始 AI 草稿）、`POST /me/plan-adjustments/{job_id}/accept`、`POST /me/plan-adjustments/{job_id}/reject`

显式配置（默认关闭，示例不含真实密钥）：

- `PLAN_GENERATION_ENABLED=false`（默认）：`free_run` 阶段始终关闭；`core`/`legacy` 阶段需显式开启。
- 生产环境开启还要求真实 HTTPS 模型服务：`LLM_PROVIDER=openai-compatible`、`LLM_API_BASE=https://...`、`LLM_API_KEY`、`LLM_MODEL`（密钥仅存服务端环境变量，小程序永不接触）。另可配置 `LLM_TIMEOUT_SECONDS`、`LLM_DAILY_CALLS`、`LLM_DAILY_TOKENS`。
- 知识检索沿用既有嵌入配置：`EMBEDDING_PROVIDER=openai-compatible` 及 `EMBEDDING_API_BASE`、`EMBEDDING_API_KEY`、`EMBEDDING_MODEL`、`EMBEDDING_REVISION`、`EMBEDDING_DIMENSIONS`；`PLAN_RAG_TOP_K`（默认 5）与可选的 `PLAN_RAG_MIN_SCORE`（未设置时不执行知识检索，生成草稿明确标示缺少知识证据；配置嵌入及阈值后只检索已发布内容，正式阈值仍待效果验收）。
- 任务由独立 worker 执行：`python -m app.plan_generation_worker --once` 领取并处理至多一个任务，`--loop` 常驻轮询；请求路径不会调用模型或嵌入服务。

验收边界：代码已附带 Vitest 页面测试与 TypeScript 构建（`pnpm test`、`pnpm build`）。编写任务的沙箱只有 Python，无法运行 Node，因此前端测试由 Codex 所在主机独立运行；本页不预先声称前端已通过。可接受的部分为 mock／本地管线的接口与页面约定以及本机后端单元测试；真实付费模型调用、语义质量评估、真实微信设备上的交互与视觉验收均**尚未完成**。用户已确认“显式起止日期＋明确可用日期＋单次上限＋连续天数上限”这一输入方式（即可配置的用户输入），但不等于已批准正式训练政策/策略、正式模型或语料；训练周期、训练约束、知识来源审核与检索阈值等仍属 D04 等待确认项，本文不新增政策假设。

## DEV-E01 知识 CLI 与固定查询集评估

以下为 E01 单次追加的使用与边界说明，历史章节保持原状。

**配置变量（全部由服务端读取，密钥不上前端、不打印）**

- `EMBEDDING_PROVIDER`：默认 `disabled`。启用时设为 `openai-compatible`，此时必须同时给出 `EMBEDDING_API_BASE`、`EMBEDDING_API_KEY`、`EMBEDDING_MODEL`、`EMBEDDING_REVISION`、`EMBEDDING_DIMENSIONS`（可选 `EMBEDDING_TIMEOUT_SECONDS`）。
- `DATABASE_URL`：本机 `.env` 已生成，勿提交。
- `disabled` 时 `index`/`query`/`evaluate` 会在连接数据库、访问模型之前以非零退出码明确报错，不发起网络请求。

**命令（在 `backend/` 下）**

```bash
uv run --frozen python -m app.knowledge_cli import FILE        # 录入并分块（草稿）
uv run --frozen python -m app.knowledge_cli index DOCUMENT_UUID # 真实嵌入适配器 + pgvector 索引
uv run --frozen python -m app.knowledge_cli publish DOCUMENT_UUID
uv run --frozen python -m app.knowledge_cli query "QUERY" --top-k 5 --min-score 0.35
uv run --frozen python -m app.knowledge_cli evaluate tests/fixtures/rag_evaluation.json --top-k 5 --min-score 0.35
```

- `query` 与 `evaluate` 必须显式给出 `--min-score`（0..1 有限数）；`query` 还需 `--top-k`，`evaluate` 的 `--top-k` 可省略（默认 5）；取值为 1..20。参数、UUID 或输入 JSON 错误时非零退出且不连接模型。
- 成功结果只在事务提交后写到 stdout（JSON）；任何失败非零、stdout 为空，错误信息不含密钥、连接串或供应商原文。
- 只检索已发布知识；草稿可索引但不会被检索命中；引用包含 `source_key`、`version`、`start_offset`/`end_offset` 与原文片段。
- CLI 不自动创建/发布知识，不抓取远程 URL，不执行知识正文里的任何内容。

**固定查询集与评估**

- `rag_evaluation.load_cases` 接受 JSON 文件或已解析 payload；每个 case 有唯一 `case_id`、`query` 与 `expected` 列表，`expected` 用 `source_key`/`version`/`start_offset` 定位原文块（不使用随机 UUID）。最多 100 个 case、每 case 最多 20 条期望，文件大小与各字段均有上限；文件只按数据解析，不 eval/exec。
- 报告字段：`total_cases`、`passed_cases`、`expected_citations`、`matched_citations`、`recall_at_k`、`empty_cases`、`correct_empty_cases`，以及逐 case 的 `expected`/`retrieved`/`missing`/`unexpected`/`passed`。空期望只有真正空结果才通过。
- 评估完全只读：不导入、不索引、不发布，不调用 LLM 或管理动作。

**边界与未完成项**

- 仓库中的 `backend/tests/fixtures/rag_evaluation.json` 标记 `purpose=synthetic_pipeline_test_only`，用显式合成测试资料与测试嵌入 double 验证“接线是否正确”。它不是语义效果评估，也不是正式知识审核；本轮不宣称任何“正式 RAG 效果达标”结论，正式资料、真实模型与效果阈值尚待确定。
- pgvector 由运维预先安装到 `public` schema，再执行 `alembic upgrade head`（`CREATE EXTENSION` 需要合适权限）。本机测试库已验证官方 v1.0.0；新环境可按官方源码以本项目 `PG_CONFIG` 编译。本轮未验证 Docker 路径。
- 不包含 E02 的生成计划、学生 HTTP 接口或前端；开发需求 `kb/chunks.jsonl` 未被导入为跑步知识。
