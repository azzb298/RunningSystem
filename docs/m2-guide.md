# M2 本机操作说明

更新：2026-11-27。此版仅用于本机开发。隐私授权、真实登录/模型、手机试跑及测试部署分别列在 TASKS.md 的 M0/M3/M4；锁屏持续记录关闭。

## 启动

项目根目录先执行：

```bash
source scripts/env.sh
backend/.venv/bin/python scripts/db-local.py start
cd backend
uv run --frozen alembic upgrade head
uv run --frozen python -m app.seed
uv run --frozen uvicorn app.main:app --host 127.0.0.1 --port 8000
```

另开终端启动分析任务进程：

```bash
cd /Users/erjiuba/Documents/ChatGPT/RunningSystem
source scripts/env.sh
cd backend
uv run --frozen python -m app.worker
```

另开终端启动后台并构建小程序：

```bash
cd /Users/erjiuba/Documents/ChatGPT/RunningSystem
source scripts/env.sh
pnpm --dir miniprogram build
pnpm --dir admin dev
```

管理后台打开 `http://localhost:5173`。用户名 `demo-school-a`，当前口令以忽略的 `.local/demo-admin-password` 为准（0600）；已按用户要求更新，不写入 README 或客户端。seed 会保留已有账号，不自动重置口令。实际口令与令牌不要发到聊天、截图或 Git。后台只监听本机，未部署或公开访问。

微信开发者工具打开 `miniprogram/`，构建产物为 `dist/`，工程 RunningSystem，AppID 已保留。默认进入跑步首页。当前项目私有配置的 urlCheck=false 是用户之前批准的本机调试设置，共享配置仍为 true；手机不能访问这里的 127.0.0.1，需要后续测试 HTTPS 环境。

## 试用流程

1. 首页登录；开发环境明确使用 mock 身份。到资料页选 DEMO 校园 A，身体资料可全部跳过。
2. 返回首页选择自由跑 / 自定计划 / 校园计划和 DEMO 场地。自定目标在计划页维护，校园模式使用本校最新已发布版本。跑前建议可选，失败不阻塞合法开跑；采用前会刷新依据。
3. 位置隐私尚未就绪时，使用“开发演示 · 200 米轨迹回放”查看界面。它是固定合成轨迹，明确标记，不代表手机测量。若希望 40 秒样本不出现尾段缺口，进入后及时结束；长时间检查页面后再结束会如实标记缺口。
4. 运动页可暂停/继续、即时开关本次语音、进入口袋模式。口袋模式按住 0.7 秒再在 5 秒内滑至末端解锁；20 秒后自动锁定。保持前台，锁屏/切出会中断采集，不补造轨迹。
5. 结束确认后先本地保存，再同步。网络失败时进入“我的 → 本地待处理”恢复；恢复联网后补传。无法完成的异常记录可明确放弃，服务端保留取消标记，本机原始分块仍保留。已同步的缓存可在设置中手动清理，清理前再次确认服务端 completed。
6. 结果页先显示服务端统计、圈数、质量和校园判定，再按需填体感/请求分析；worker 运行后点击刷新分析状态。“我的”查看任务进度、本周运动、历史和趋势；统计只指本小程序保存的记录。
7. 后台按学校范围编辑场地、填写时段通知、创建/选择计划。几何和规则编辑器有单位说明，提交由服务端严格校验；发布产生不可变新版本。复核必须写理由，保留原判定、旧快照和审计，每日上限不可绕过。

## 模型配置与检查

`.env.example` 列出配置。默认 `LLM_PROVIDER=mock`，不调用付费服务。真实服务需要在受保护的 `.env` 配置 `LLM_PROVIDER=openai-compatible`、`LLM_API_BASE`（指向含 `/v1` 的根路径）、`LLM_API_KEY`、`LLM_MODEL`；客户端没有供应商密钥。候选默认值为整个请求 15 秒、每日 20 次、保留 30000 token。连接建立失败最多重试一次；读取超时不会盲目重发。生产配置拒绝 mock。

完整检查与本机 HTTP 回放：

```bash
scripts/check.sh
backend/.venv/bin/python scripts/replay-m2.py
scripts/export-openapi.sh
```

HTTP 回放只允许 development + mock，使用新建的合成 DEMO 身份和轨迹，产生一条开发记录；不会发布计划或人工复核成绩。结果写入 `docs/evidence/m2-http-replay.json`。离线语音随包可用，重新合成时参见 `scripts/generate-voice.py` 和音频目录的 ORIGIN.md；常规构建无需 eSpeak 或网络。

结果与限制见 `docs/evidence/m2-validation.md`；开发版本不等于真机验收或正式发布通过。
