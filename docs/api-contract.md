# A/B阶段增量契约（2026-12-07）

本节覆盖下方历史M1/M2契约中冲突的内容；完整字段见[OpenAPI](openapi.json)。默认`RELEASE_STAGE=free_run`，仅开放自由跑及公共记录。`legacy`用于已有实现回归，不代表三模式新需求已完成。

- `GET /api/v1/capabilities`：返回`release_stage`、`run_modes`、`features`及历史时间口径。当前只开放`free`；计划、助手、跑签、养成及学校头图配置关闭。前端无法取得能力信息时默认最小功能集。
- `POST /runs`：当前拒绝新建custom/campus，返回409 `MODULE_NOT_ENABLED`；已有会话补传和结束路径保留。
- `RunOutput`新增`validity`（valid/invalid/unassessed、原因、来源及候选策略版本）和`extensions`（是否具备后续结算资格，各后续模块显式not_integrated）。`completed`为传输结算状态，不等于valid。`decision`仍为旧任务判定，不与validity混用。
- `StatisticsOutput.processed_segments`：原始点序号对组成的处理线段，原坐标保持不变。新结果地图与距离采用同一处理结果；旧结果可无此字段。
- `GET /me/runs?month=YYYY-MM&limit=20&offset=0`：月份按Asia/Shanghai的started_at归档，范围左闭右开；返回分页items/next_offset及整个月summary。summary含valid_count、invalid_count、replay_count、distance_m、moving_s。有效汇总排除异常和DEMO回放；不传month兼容旧列表。
- `GET /me/overview`：仅累计有效前台记录，异常与DEMO不进入本周和28天趋势。
- 旧`POST /admin/runs/{id}/reviews`已退役，授权访问返回410 `REVIEW_RETIRED`；GET历史仍可查。不提供任何人工改结算的新入口。
- 仅旧legacy回归模式可访问分析／体感API；它们仍拒绝invalid记录。free_run阶段返回409 `MODULE_NOT_ENABLED`且worker不处理旧任务。
- `GET/POST /admin/accounts`：本校账号目录／创建；创建仅school_super或platform，可创建teacher/school，不允许从此接口提升为超级管理员。
- `GET/POST /admin/courses`：授权课程目录／管理员建立课程及班级，教师必须同校。
- `POST /admin/courses/{id}/invitations`：授权教师或管理人员生成7天单人邀请，服务端只存令牌摘要，原令牌仅返回一次。
- `POST /me/course-invitations:accept`：学生提交invitation_token，要求绑定学校相符；行锁和用户锁保证并发消费一致，同一用户重复接受幂等。不会自动改学校。
- `GET /me/courses`：本人当前学校的课程关系。
- 管理端记录列表、详情、原始点及旧审计使用相同资源范围。教师只读授权课程中加入后的同校学生记录；学生仅本人，学校管理员按会话学校快照。越权记录统一404。

正式学校认证、转校历史规则及多人管理标记策略未冻结，当前开发约定见[A/B验收](design/04-A至B阶段实施与验收.md)。

---

# M1 接口与计算口径

版本：m1-2026-11-26.1；业务时区 Asia/Shanghai。本契约对应当前后端、小程序调试页及共享回放样本，未验证参数列为候选值。

## 基本约定

- 根路径 `/api/v1`；JSON；资源 ID 为 UUID 字符串。请求时间必须带时区，服务端标准化为 UTC；PostgreSQL 连接时区强制 UTC。界面和每日计入使用 Asia/Shanghai。
- 距离米、时长秒、速度米/秒、配速秒/公里、热量千卡。禁止将公里数直接写入米字段。
- 未测量值用 null：无有效距离时配速为 null，无体重时热量为 null，无检查区域时 lap_count 为 null。0 圈只用于实际执行了计圈且尚未形成完整循环的情况。
- 所有请求返回 `X-Request-ID`；传入合法 UUID 可沿用。错误返回真实 HTTP 状态及 `error: {code, message, request_id, details}`；验证错误只返回字段位置/类型，不回显输入、密码或令牌。
- 列表接受 `limit`（1 至 100，默认 50）和 `offset`，响应 `{items, next_offset}`。按创建时间与 UUID 排序，轨迹按 seq 排序；这是有界 offset 分页，不承诺跨请求数据库快照。
- 请求与关键运动/热度响应的机器 schema 在 `docs/openapi.json`；运行后也可访问 `/docs` 和 `/openapi.json`。

## 身份与权限

- `POST /auth/mock`：`{mock_subject: "m1_replay_example"}`。仅非 production 且 AUTH_MODE=mock 可用，响应显式 `mock: true`。这是允许开发者指定身份的调试入口，不代表微信身份已核验。
- `POST /auth/wechat`：`{code: "一次性 code"}`。仅 AUTH_MODE=wechat 调用官方 jscode2session 适配器；缺配置返回 503，网络/上游/解析失败返回明确失败。不能在失败时悄悄转 mock。
- `POST /auth/admin`：用户名和密码，密码采用 scrypt 哈希。未配置管理员不会开放无口令登录。
- 登录成功返回 access_token、token_type、expires_at、subject_id、identity_kind。使用 `Authorization: Bearer <token>`；数据库只保存随机令牌的 SHA256，不保存明文令牌。学生令牌 24 小时、管理员 1 小时；`POST /auth/logout` 撤销当前令牌，返回 204。
- 自己的记录、计划和资料在查询时按 user_id 过滤，越权资源返回 404；管理员接口需要管理员令牌，并在服务端按学校范围校验，跨校返回 403。用户自选学校不授予管理员权限，也不代表学校认证。
- 真实登录适配器已写入，但没有用真实凭据调用；TASK-034 继续待验收。正式安全/隐私及限流验收仍属于 TASK-033，M1 不是生产上线结论。

## 资料、场地与计划

- `GET /schools`、`GET /venues?school_id=...`、`GET /venues/{id}`：可浏览目录，不请求定位，不创建在场样本。演示数据附 is_demo=true；GCJ02 与坐标字段固定。
- `GET /me/profile`；`PATCH /me/profile`：只更新传入字段，显式 null 清空可选身体资料。学校、身高、体重、目标、跑步基础可空，返回来源 self_reported 与更新时间。活动/待补传会话期间禁止更换学校。
- 小程序 wx.request 的 method 类型不支持 PATCH，因此提供等价动作入口 `POST /me/profile:update`；它接受相同的 ProfilePatch schema，保持字段缺省与 null 的区别。
- `GET/POST /me/plans`、`PUT/DELETE /me/plans/{id}`：自定计划；至少设置距离或时长，配速上下界一致。删除为停用，已有会话保留自己的快照。
- `POST /admin/schools` 仅平台管理员；`POST /admin/venues`、`PUT /admin/venues/{id}` 为场地创建/完整替换；学校管理员只能操作授权学校。
- `POST /admin/venues/{id}/notices`：生效起止时间、关闭标记、原因。当前关闭通知优先于开放时段；unknown 与 closed 明确区分。外校条件未确认时不允许按已获准进入处理。
- `POST /admin/campus-plans` 创建计划；`POST /admin/campus-plans/{id}/versions` 发布新版本。包含明确认可场地、最低距离/圈数、配速、计时/计距口径、星期/时间窗、每日上限、累计目标。只有显式认可场地才可跨校计入。
- `GET /campus-plans` 返回本人学校计划及最新版本；`GET /me/task-progress` 返回本人按计划累计的计入次数/距离。
- 已发布版本由 PostgreSQL trigger 禁止 UPDATE/DELETE，修改必须发布新版本；每个会话保存规则、场地边界/计圈区域、体重和算法版本快照。管理员后来更新规则或场地，不改变旧会话的判定输入。

## 开始、补传、结束

`POST /runs` 必须带 `Idempotency-Key`（8 至 100 个字母、数字及 `_.:-`）。示例：

```json
{
  "client_uuid": "00000000-0000-4000-8000-000000000001",
  "mode": "free",
  "started_at": "2026-11-26T02:00:00Z",
  "venue_id": null
}
```

mode 为 free/custom/campus。custom 必须绑定本人的 user_plan_id；campus 必须绑定本校当前发布的 plan_version_id 及认可 venue_id。校园计划在线创建，开始时间需在服务器当前时间 ±60 秒内；开发回放的自由/自定会话支持过去 7 天内开始。所有模式禁止未来超过 30 秒以及超过 6 小时的单次记录。

每用户最多一个 running、paused 或 awaiting_upload 会话；`GET /runs/active` 查找。重复 begin 键与规范化请求内容相同返回同一资源；内容不同返回 409。client_uuid 全局唯一。幂等返回的是该资源的当前规范状态，不承诺缓存开跑时的旧响应。

- `POST /runs/{id}/points:batch`：`{points: [...]}`，1 至 500 点，seq 从 1 起、最大 100000。每点有 collected_at、latitude、longitude、accuracy，可选 speed_mps。坐标和数值必须有限且合法。
- `POST /runs/{id}/events:batch`：`{events: [...]}`，1 至 100 个事件，单会话最多 1000；每个事件有递增 seq、全局 event_id、occurred_at、kind（pause/resume/hide/show/location_gap）。
- 两类 seq 分开编号。允许乱序补传；同 seq 同规范内容重复接受，不同内容返回 409。整批有冲突则整批回滚。事件按连续前缀校验状态，非法继续/重复暂停等拒绝；缺口后的事件先缓冲，最终必须形成合法完整序列，不能修补成虚构事件。
- 响应 accepted_seqs 是已确认序号，不以客户端已发送代替服务端确认。数据终态后禁止追加，包含重复点重发；应先读终态完成对账。
- `POST /runs/{id}/finish` 也需要幂等键，内容为 ended_at、last_point_seq、last_event_seq。不接受客户端提交的距离、圈数或“达标”结论。

```json
{
  "ended_at": "2026-11-26T02:00:40Z",
  "last_point_seq": 5,
  "last_event_seq": 0
}
```

若只收到 1、2、3，状态为 awaiting_upload，statistics/decision 仍为 null，missing_points 返回 `ranges: [[4,5]], missing_count: 2`；缺口过多时最多返回 100 段并标记 truncated。此状态尚未计入，仍占据活动会话。补齐 5、4 后，用**相同结束声明和键**重试，服务端才计算统计和判定。结束声明一旦接收不可更改；超出已声明尾序号/结束时间的数据拒绝。

finish 重试不会重复建档或计入；completed 后返回同一规范结果及空缺口对象。`POST /runs/{id}/abandon` 带 reason 可放弃未完成/待补传会话；不能把已完成记录重新打开或放弃。无自动补造/超时达标路径。

状态流：running ⇄ paused → awaiting_upload → completed；running/paused 可在数据齐全时直接 completed；上述非终态可 abandoned。completed 代表服务端已保存和校验，校园 decision 仍可能 not_completed 或 pending_review。

`GET /runs/{id}`、`GET /me/runs`、`GET /runs/{id}/points` 仅本人可读；`GET /admin/runs/{id}` 仅有对应学校权限的管理员可读摘要，不开放 AI 修改成绩的接口。

## 距离、计时、计圈与规则

- recorded_distance_m 是相邻有序、间隔不超过 15 秒的原始点连线累计，可能含漂移/异常，不当作真实物理距离承诺；effective_distance_m 排除不合格段、暂停、离开前台、跳点和静止抖动。
- 候选精度上限 30 米、相邻最大间隔 15 秒、合理速度上限 10m/s；静止锚点阈值按 3 至 10 米及精度控制。长间隔/序号缺口断段，不跨缺失位置补直线；原点保留，保存质量标记和算法版本。
- elapsed_s 按事件时间计算总经过时间；moving_s 只扣除明确 pause/resume 区间，不数界面定时器 tick。离开前台不虚构移动，缺口纳入质量；未填暂停不能据此删掉真实经过时间。
- 统计平均配速使用有效距离与 moving_s，并另返回平滑配速、公里分段。跨质量异常的分段配速为 null。校园规则自己的 decision 明确 timing_basis=elapsed/moving，默认 elapsed，暂停不能绕过该口径。
- 热量仅在有自填体重和有效距离时粗估 `weight_kg * distance_km`，返回依据。不是心率或身体能力测量。
- 四区有序计圈支持任一区域起步、forward/reverse；完整通过其他三区并回到起点才计一圈。采用区域迟滞和去抖，同区停留不推进；逆向/缺区重置部分进度，断段或暂停清空未完成圈。区域不允许重叠，现场半径仍需校准。
- 规则按开始快照检查场地、整次时间窗、有效距离/圈数、配速、每日上限。夜间跨日时间窗归起始日；日上限按开始时 Asia/Shanghai 业务日期计算。
- decision 为 completed/not_completed/pending_review，并返回 reasons、credited 与判定计时/计距口径。质量不足优先待复核。TaskCredit 对 session 唯一，用户行锁序列化开始/结束和日上限；事务保证并发不重复计入。

## 样本热度

`GET /venues/{id}/heat` 只返回聚合，包含 active_sample_count、as_of、newest_sample_at、freshness、sample_status、relative_level、baseline_version、is_demo 与参数版本，不返回他人位置/身份。

只有有场地的 running 会话、当前实际在边界内、精度/时间/相邻跳点检查合格且最近 120 秒更新的点计入。浏览或选场地不算；暂停、离开前台、结束、放弃、无效点、离场和超时移出。恢复后必须收到恢复时间之后的新点。旧点补传不能仅因“刚收到”而复活样本。

窗口 120 秒、建议刷新 30 秒在 `app/parameters.py`；算法候选阈值在 `app/calculation.py`，修改需升版本并回放。当前没有现场基线，relative_level 和 baseline_version 始终 null，sample_status 为 insufficient/expired/no_samples。0 样本不代表无人；过期样本不称为实时总人数。参数未经真机校准。

## 共享样本与验证边界

`tests/fixtures/m1-replay.json` 为虚构 GCJ02 四边形：理论约 200 米、40 秒、完整一圈；暂停样本为经过 60 秒、运动 42 秒、约 200 米、不完整圈。Python 与 TypeScript 都读取该同一文件并核对预期；生成 TS 文件不作为手工维护的第二份事实来源。

微信 M1 调试页还会实际请求本机后端，执行乱序/重复点 → 缺尾点结束 → 补传 → 重复结束 → 进度/热度查询。开发身份、演示轨迹、真实数据库验证和手机实测分别标记；真实微信登录、手机采集、现场参数和正式部署仍按后续任务验收。


## M2 增补（2026-11-27）

新增 `/assistant/pre-run`、`/fortune/draw` 和 `/fortune/today`；结果包含 source/status/is_mock、input_hash、依据及过期时间。供应商只在服务端候选与事实代码中选择，无权写入校园成绩。`/assistant/usage` 返回应用层调用/预留 token 与供应商上报用量，不能等同于货币账单。

`POST /runs/{id}/analysis` 按当前统计/资料/反馈/判定输入版本复用数据库任务，GET 查询对应当前版本；worker 使用租约领取和恢复，结果不明的已预留调用使用模板，避免同输入重复付费。反馈为可选 easy/moderate/hard。每日跑签按 Asia/Shanghai 日期唯一，不持有训练参数。

开跑可带 recording_source=foreground/replay。replay 仅允许非生产 mock 及 DEMO 场地，显式保存在快照中。自定模式可带经过同样边界校验的 cached_target 作为离线开跑目标，校园仍必须在线创建并使用最新已发布版本。`POST /runs:cancel-start` 按同一 client_uuid 原始请求持久化放弃标记，避免延迟开始重试复活已取消记录；不删除本地轨迹或放行成绩。

管理端新增 school-scoped catalog/runs/points/reviews/audits。复核使用唯一 review_key 与非空理由，保存之前/之后结论；原始判定数据库禁止覆写，计入记录保留唯一 session_id，撤销只标 active=false，恢复仍受每日上限约束。AI 输入变化不会自动复核。

新增 `/me/settings` 与 `/me/overview`，后者仅统计本小程序已保存记录，业务时区上海，不代表全天步数。详细 schema 见最新 docs/openapi.json。


## 宠物接口雏形（2026-12-07）

可选开发模块，完整规则和试用步骤见[宠物接口雏形](pet-prototype.md)。`PET_ENABLED=true`时开放`GET /me/pet-state`、`GET /me/pet-collection`、`GET /me/pet-events`，均只查询本人。关闭返回409 `PET_NOT_ENABLED`。生产环境拒绝启用这套未冻结原型规则。

有效且非replay的运动在finish同一事务内结算奖励，结果位于`run.extensions.pet_reward`。已有鸡蛋或在养鸡时写能量；没有在养对象时随机掉蛋且本次无能量。未掉蛋的结果也固定保存，不因结束重试重抽。异常／回放返回excluded，不产生奖励流水。旧已结束记录不补发。宠物禁用时，未结算过宠物的记录继续返回not_integrated。

查询状态／图鉴会在同用户锁内校正阶段；独立`python -m app.pet_worker`支持离线阶段推进。不提供领取或人工修改宠物的公网接口。其他任务／个人计划扩展仍为not_integrated，不代表三模式新结算已经完成。


## DEV-C01 发布可靠性增量（2026-12-09）

新增 `POST /api/v1/admin/campus-plans/{plan_id}/versions:publish`，成功及幂等重放均为201。请求包含 `rules`（沿用 Rules）、`expected_version`（当前最新版本号，无版本时为0）、`request_key`（8—100位字母、数字、下划线、点、冒号或连字符）。响应沿用版本详情 `id, plan_id, version, rules, published_at`。

服务端校验学校管理权限并锁定计划。相同计划、请求键、发布人和规范化内容返回原版本，即使随后已发布新版本或计划已停用；权限每次重新检查。同键不同内容／发布人返回409 `IDEMPOTENCY_CONFLICT`；旧版本发布返回409 `VERSION_CONFLICT`；新请求发布已停用任务返回409 `PLAN_INACTIVE`。非法字段422，资源不存在404，越权403。版本与审计在同一事务内写入，数据库唯一约束和原有不可变触发器同时保留。

管理端已改用新接口，在当前页面中保留失败请求键用于重试；编辑内容改变产生新键，版本冲突后需显式重新载入最新规则。旧 `POST .../versions` 为兼容既有调用保留，不具有新接口的请求幂等保证；后续迁移应单独处理其退役，不能宣称所有发布入口已统一。`release_stage=free_run` 仍关闭学校任务模块，未启用三模式结算。

迁移 `campus_publish` 为旧版本增加可空请求元数据，不重写历史规则。回退会删除新请求元数据和唯一约束、失去此前幂等重放信息；应用应与迁移一起回退，须保留备份。


## RAG 前 core 阶段补充（2026-12-10）

- 个人日程：GET /me/personal-plans、GET /me/personal-plans/{id}、POST /me/personal-plans/drafts、POST /me/personal-plans/{id}/versions/{version_id}:confirm、GET /me/personal-plan-items。确认校验内容和日程两个版本；草稿来源 manual_test，未接入 AI。
- 开跑可附 personal_plan_item_id 与 personal_schedule_version；仅计划跑／校园跑，当天未完成训练项，在线确认。结束响应 extensions 分别返回 school_task、personal_plan、pet_reward；三个结果在同一结算事务保存。
- 学校草稿：GET/POST /admin/campus-plans/{id}/drafts；发布使用 /versions:publish。scope 包含 audience（school/courses）、course_ids、starts_on、ends_on，日期按北京时间含首尾。core 不接受无范围发布，旧 /versions 写入口返回 410。
- 管理标记：GET/POST /admin/runs/{id}/marks。写入 value（valid/invalid）、reason、expected_version、UUID request_key；冲突 409，历史只追加，不改变系统结算。旧 reviews 写入口保持 410。
- 管理查询：/admin/runs、/admin/overview、/admin/students、/admin/students/{id} 使用相同授权筛选；学校、课程、班级、任务、学生、日期、系统有效性和管理标记可筛选。统计与标记分别列示。/admin/courses/{id}/invitations 只返回授权范围的状态，不返回令牌或哈希。
- 新增迁移 personal_plans → plan_settlement → task_management；已发布版本及管理历史由数据库触发器保护。具体请求字段见同步导出的 openapi.json。
