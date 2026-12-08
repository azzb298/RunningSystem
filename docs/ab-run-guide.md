# 自由跑最小闭环：本机使用与恢复

更新：2026-12-07。当前范围为A/B阶段，详细状态见[实施与验收](design/04-A至B阶段实施与验收.md)。

## 启动

已安装依赖的当前工程，在根目录运行：

```bash
source scripts/env.sh
backend/.venv/bin/python scripts/db-local.py start
```

升级时先备份再应用迁移；本轮已执行成功，后续重复执行会另存备份并检查当前迁移：

```bash
backend/.venv/bin/python scripts/upgrade-ab.py
```

一个终端启动后端：

```bash
source scripts/env.sh
cd backend
RELEASE_STAGE=free_run .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```

另一个终端启动管理端：

```bash
source scripts/env.sh
pnpm --dir admin dev --host 127.0.0.1
```

访问管理端`http://127.0.0.1:5173`，后端文档`http://127.0.0.1:8000/docs`。A/B阶段不需要启动AI worker；误启动时会提示该阶段停用并退出。

小程序构建：

```bash
source scripts/env.sh
pnpm --dir miniprogram build
```

微信开发者工具导入`miniprogram/`，它读取`dist/`。默认后端地址为本机8000端口；这适用于同一电脑上的开发者工具。手机真机不能用127.0.0.1访问电脑，正式域名、HTTPS与微信位置隐私配置请按[平台准备](platform-readiness.md)处理。没有进行新的安全开关绕过。

## 学生端试用

1. 首页登录开发身份，在资料页选择DEMO学校并保存。自选学校不代表已经通过校方身份认证。
2. 回首页，默认只显示自由跑。可不选场地，或选择明确开放的DEMO场地。
3. 用“开发演示 · 200米轨迹回放”检查界面和后端连接；回放明确标记为DEMO，不进入正式有效次数与里程。
4. 正常使用“开始跑步”需要微信位置隐私授权和实际设备定位。记录期间保持前台，使用常亮和防误触；锁屏持续记录关闭。
5. 结束后查看跑步详情，再到“我的 → 每月跑步记录”切换月份。异常仅保留历史，显示原因，不计入有效统计。
6. 网络中断后从首页／个人页恢复并补传。本地缓存丢失时，首页提示服务端未完成会话；优先回原设备处理，确实无法恢复时可确认放弃。已上传的原始点保留，丢失点不补造。

## 管理端试用

本轮保留原`demo-school-a`账号，新增独立`demo-super-a`账号。后者仅用于DEMO校园的账号管理，没有提升原账号权限。现有开发口令保存在忽略的`.local/demo-admin-password`，文档与日志不展示其内容。

如在另一个已初始化的本机mock数据库中需要建立演示超级管理员：

```bash
source scripts/env.sh
cd backend
.venv/bin/python -m app.seed_org
```

- 超级管理员登录后，在“账号与课程”创建教师账号。密码至少12位；不写入前端持久化存储，提交成功后清空表单。
- 管理员选本校教师创建课程和班级，然后生成单人邀请。页面显示的邀请仅用于对应学生加入；程序不会自动发送给任何人。
- 学生在“我的 → 学校与可选资料 → 我的课程”粘贴邀请加入，先确保已保存相同学校。
- 教师登录后只显示授权记录与课程入口；只能读取入课后的同校学生记录。
- “跑步记录”可查询系统有效性、原始点、快照与旧人工审计。旧改分按钮已移除，POST旧接口也返回410。
- 新管理标记属于DEV-D03，本阶段不提前实现；它今后也不得改动系统结算。

## 检查命令

```bash
scripts/check.sh
backend/.venv/bin/python scripts/replay-ab.py
scripts/export-openapi.sh
```

`check.sh`使用`running_test`中的独立临时schema，不把开发库作为测试库。HTTP回放需要后端正在运行，只创建明确标记为回放的DEMO记录，不用于冒充真机GPS验证。检查证据见`docs/evidence/ab-*`。

## 备份与回滚边界

`upgrade-ab.py`仅允许本机`running_dev`，先生成权限0600的`.local/backups/before-ab-*.dump`，然后在迁移事务内核对历史表数量。备份可能含账号和运动数据，不应提交Git或公开分享。

迁移为新增字段、索引与组织关系表，旧运动原始点、人工审计和计入流水不批量重算。升级前后数量记录在[迁移证据](evidence/ab-migration.json)。

有新增教师或超级管理员时，组织迁移的降级会主动拒绝，避免静默删除角色含义；也不能直接在开发库试删新增表。需要回滚时，应先另备份当前库，再把升级前dump恢复到另外一套隔离数据库，核验记录与外键后再决定切换。本轮已将完整备份恢复到另建临时库并验证成功，随后删除临时库；证据见[恢复演练](evidence/ab-restore.json)。可用`backend/.venv/bin/python scripts/verify-ab-restore.py`重复这一受限演练，它不会覆盖原库。

当前目录已有大量未跟踪原文件，本轮未自动暂存／提交整个目录。修改前的代码快照已另存`.local/backups/source-before-ab-20261206.zip`，不替代长期版本管理。
