# 宠物接口雏形

更新：2026-12-07。已实现开发原型，按用户授权先于个人计划模块开发；已接首页胶囊、养成面板与面板内图鉴，正式养成参数及真机验收仍未完成。

## 1. 当前可用范围

- 当前宠物、已归档图鉴、本人事件列表三个GET接口。
- 有效自由跑结束时自动结算；同样复用共同finish路径，但新校园／个人计划结算仍未集成。
- 无对象随机掉蛋、已有蛋／青年／成年时必得能量；无效与开发replay不获奖励。
- 蛋 → 青年 → 成年 → 归档；能量与最短时间共同控制推进，逾期消失，图鉴保留。
- 事务、用户行锁、唯一奖励流水和事件键防止重复结算；后台阶段worker与接口校正使用同一用户锁。
- 生产配置禁止启用，避免把暂定参数用于真实学校。

本机`.env`已设置`PET_ENABLED=true`，开发库已备份并升级。正在运行的旧API进程需重启才能加载新代码和配置。仓库`.env.example`仍默认关闭，其他开发环境按需显式开启。

## 2. 原型暂定参数

以下只用于先跑通逻辑，不代表用户已经确认最终值：

- `PET_DROP_PROBABILITY=0.35`：无在养对象时35%掉蛋。
- `PET_ENERGY_PER_KM=10`：每公里10能量，按本次有效米数计算后向上取整；有效距离大于0时至少1能量。
- `PET_HATCH_ENERGY=30`、`PET_YOUTH_ENERGY=50`、`PET_ARCHIVE_ENERGY=100`：三个阶段门槛。
- 一名用户同时支持一只在养对象，归档／消失后可以开启下一轮；未加永久性的单宠物数据库约束。
- 按满24小时计天；蛋最早3天、9天到期，青年最早3天、7天加3天保留期，成年15天加3天保留期。
- 暂允许青年／成年在保留期内补能量完成阶段；在最终消失时刻，消失优先于推进。
- 每次推进重置阶段能量，余量不结转；阶段时间从系统实际处理推进时开始，不回溯推断历史成长时间。
- 按结算时的养成状态发放。延迟上传不会把能量回填给已经消失的旧对象。
- 阶段会先校正再发放奖励；本次刚获得鸡蛋的跑步不补发能量。

新鸡蛋保存完整规则快照及内容摘要版本。修改环境参数只影响新一轮对象，当前对象仍用其既有快照。GET响应包含`prototype:true`及规则详情。

尚需冻结：正式概率、距离门槛与能量比例、多只持有、能量结转、计天与宽限期、延迟上传口径。后续正式版本需要迁移设计，不能只删除prototype标签便上线。

## 3. API

根路径`/api/v1`，学生登录令牌使用`Authorization: Bearer <token>`。管理员不能冒充学生查询宠物，客户端无传入user_id的入口。

### GET /me/pet-state

返回：

- `prototype`、`as_of`：原型标记与服务端检查时间。
- `current`：没有在养对象时为null；否则包含id、stage、energy、energy_target、progress（0—1）、stage_started_at、earliest_transition_at、deadline_at、expires_at、in_grace、rules。
- `new_pet_rules`：新一轮对象将采用的配置，可能与当前对象快照不同。

查询会在同一事务中校正已满足的成长或到期状态，不是完全无副作用的快照读取。接口失败不能在前端当作宠物已经消失。

### GET /me/pet-collection?limit=50&offset=0

返回`items`和`next_offset`，仅包含本人的archived对象及归档时间。读取时也执行阶段校正，符合归档条件的对象会进入图鉴。过期对象不删除既有归档记录。

### GET /me/pet-events?limit=50&offset=0

返回本人的奖励及阶段事件：id、pet_id、kind、payload、created_at。kind包含egg、energy、youth、adult、archived、expired。客户端按事件id防止重复动画；该接口不自动标已读，也不用于领取奖励。读取事件前可先查询当前状态获取最新阶段。

三接口关闭时409 `PET_NOT_ENABLED`；未登录401，非学生身份403；limit范围1—100、offset范围0—10000，沿用当前分页约定。

### 现有 POST /runs/{id}/finish

接口输入不变，不能上传自报的能量或“已达标”结论。返回`run.extensions.pet_reward`：

```json
{
  "kind": "energy",
  "amount": 2,
  "pet_id": "<uuid>",
  "rule_version": "pet-prototype-v1:<digest>",
  "prototype": true
}
```

上述2只是示例。kind为egg时amount=0；未掉蛋为none、amount=0；无效／replay为excluded并带原因。无效不写奖励流水。未启用时原有not_integrated保持。

运动结果、奖励流水、能量和阶段事件在同一结束事务中提交。失败全部回滚，重试再次处理；提交后响应丢失，重试返回保存的同一结果。旧已完成记录不追溯补发，关闭再开启也不对旧完成记录重新结算。

## 4. 本机试用

在项目根目录：

```bash
source scripts/env.sh
backend/.venv/bin/python scripts/upgrade-pets.py
```

该脚本只接受本机running_dev，先pg_dump备份，再迁移并核对历史行数；迁移证据见[evidence/pet-migration.json](evidence/pet-migration.json)。重复运行会再生成一份备份，不重发历史奖励。

`.env`设置`PET_ENABLED=true`后，重启API：

```bash
source scripts/env.sh
cd backend
uv run --frozen uvicorn app.main:app --host 127.0.0.1 --port 8000
```

在后端Swagger `/docs`中使用现有学生登录取得令牌，授权后依次查询三个GET接口。`/capabilities`中的pet=true表示后端原型开启，同时控制首页胶囊入口；当前构建已接入。

掉蛋试用可暂设置`PET_DROP_PROBABILITY=1`并重启API：

1. 完成一条系统有效且不是replay来源的自由跑，第一次得到蛋、零能量。
2. 再完成有效自由跑，增加能量；重复finish不再增加。
3. 查询状态和事件验证进度，达到最短时间及门槛后推进阶段。
4. 无效记录或小程序“开发回放”不发奖，不能使用回放冒充真实运动成果。

快速验证全部生命周期无需等现实天数：隔离测试通过可控时钟覆盖边界。没有对外的改时间、发蛋、领能量接口，不改开发库用户记录来演示成长。

## 5. 后台阶段推进

独立于AI worker：

```bash
source scripts/env.sh
cd backend
uv run --frozen python -m app.pet_worker --once
# 持续运行，每30秒检查一次
uv run --frozen python -m app.pet_worker
```

仅在PET_ENABLED时处理；按用户事务串行化，与跑步结束、状态查询竞争时不重复推进。无在线用户也能处理阶段。当前是全量活跃用户扫描的简易worker，适合开发原型；大规模定时索引、租约及运维监控留待正式化。

## 6. 数据与代码

- `pet_instances`：当前及历史对象、阶段能量、时间、规则快照；archived对象自身就是图鉴条目。
- `pet_run_rewards`：每条运动唯一的奖励决策与能量入账流水，包括none结果。
- `pet_events`：奖励与阶段事件，唯一事件键。
- `run_sessions.pet_reward`：finish响应的持久化奖励摘要，重试不依赖当前配置或当前宠物状态。
- 服务：`backend/app/pets.py`；worker：`backend/app/pet_worker.py`；迁移：`backend/alembic/versions/0006_pet_prototype.py`。

人工管理标记无宠物写入口；原始运动与旧成绩不重算。已有API／worker不需要LLM或模型密钥。

## 7. 验证结果与限制

2026-12-07验证：ruff通过；新增10项宠物测试、完整后端90项测试在真实隔离PostgreSQL全部通过，无跳过。

覆盖未启用、未登录／管理员拒绝、本人隔离、概率未命中、规则快照、不补发旧记录、有效／异常／replay、并发finish、事务注入失败回滚、最早3天、青年保留期、成年加能量、归档保留、9／10／18天精确到期及事件去重。

开发库迁移已先备份并核对原始历史行数。首页胶囊和面板已实现，小程序69项测试与构建、微信原生WXML/WXSS编译通过；尚未取得真实微信窗口截图及真机验收，也未做正式业务参数校准、生产部署或持续worker负载验收。

首页已按UI规范接入胶囊与底部养成面板；个人页没有养成和图鉴入口。完整设计仍见[UI规范](UI设计规范.md)及[开发任务拆分](design/03-开发任务拆分.md)。


## 8. 首页使用与显示排查

2026-12-07补齐前端组件`pet-companion`和宠物服务类型。首页按capabilities.pet挂载，放在开始按钮上方；未登录显示登录提示，无对象显示等待鸡蛋，有对象显示对应阶段和能量。点击打开面板，“查看图鉴”在面板内切换。退出页面关闭面板并恢复原生Tab；请求失败与无对象分别展示，账号切换清除旧数据。

本次在线核对发现旧8000进程未加载宠物路由，已确认属于本项目后重启，在线验证pet=true且路由存在。小程序dist已重新构建。若微信开发者工具仍停留旧画面，点击“编译”刷新该工程；不需要开启IDE服务端口或清除账号数据。

自动刷新IDE的CLI调用因工具服务端口关闭未完成，窗口连接也未成功；原生模板和样式通过独立编译器检查。本地浏览器WXML适配预览位于`output/ui-validation/pet-home/`，仅检查样式布局，使用明确的示例状态，不是真实微信截图或真实宠物记录。
