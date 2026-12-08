# RunningSystem 本地需求知识库

本知识库供项目实现前检索需求、页面规则、技术提案、任务状态和验收边界。数据范围仅为用户指定的五份 Markdown 文档；没有导入其他文档正文、外部知识或当前代码结论。源文档中的链接保留为引用，不表示链接目标的正文已经收录。

## 结构与来源

- `chunks.jsonl`：UTF-8 JSON Lines，每行一个完整 JSON 对象，中文直接保存，便于 grep；无空行、无跨行 JSON 对象。
- `README.md`：知识库结构、ID 规则、检索方式、来源快照与校验说明。
- 项目根目录 `agents.md`：用户指定的项目约束。知识库整理没有修改五份原始 Markdown 文档。

五份来源及分块数量：

- `docs/UI设计规范.md`：36 块。
- `docs/design/01-原型设计.md`：28 块。
- `docs/design/02-技术架构设计.md`：38 块。
- `docs/design/03-开发任务拆分.md`：35 块。
- `docs/design/04-A至B阶段实施与验收.md`：18 块。

共 155 块，覆盖 135 个有正文的标题小节。只有标题、没有直接正文的父小节不单独创建空块，父标题保留在子块的 `section_path` 中。

每行固定包含七个字段：

- `chunk_id`：唯一检索和引用标识。
- `doc`：原始文档相对项目根目录的路径。
- `section_path`：从文档总标题到正文所属标题的字符串数组，保留原始标题文本和层级。
- `text`：可以独立阅读的信息块，包含来源日期、对象和设计／实施状态；正文中的相对文件引用已转为相对项目根目录的路径。
- `summary`：不超过 40 字的一句话结论，只用于快速筛选，实施时必须读 `text`。
- `aliases`：术语、简称、别称和用于召回的常见误写，例如“图签”用于查找“图鉴”，“密等”用于查找“幂等”。误写只是检索入口，不是正式产品用词，也不代表业务语义等价。
- `questions`：每块 3 个查询问题，包含 1 个技术主题问法及 2 个口语问法；问题只用于召回，不产生额外事实。

## chunk_id 命名规则

格式为 `chunk-<文档码>-<标题码>-<两位块序号>`，三部分共同确定唯一 ID。

文档码固定映射：

- `ui` → `docs/UI设计规范.md`。
- `prototype` → `docs/design/01-原型设计.md`。
- `architecture` → `docs/design/02-技术架构设计.md`。
- `tasks` → `docs/design/03-开发任务拆分.md`。
- `ab` → `docs/design/04-A至B阶段实施与验收.md`。

标题码规则：文档总标题下的直接说明使用 `intro`；数字标题的点转成连字符，例如 `3.1` → `3-1`；页面、流程、任务编号改成小写，例如 `S02` → `s02`、`F01` → `f01`、`DEV-E06` → `dev-e06`。块序号从 `01` 开始，只在同一来源标题内部递增，不表示跨文档优先级或全局行号。

例如：

- `chunk-ui-6-01`：UI规范第6节“养成业务在UI中的表达”的第1块。
- `chunk-architecture-6-2-03`：技术架构第6.2节“跑步与历史”的第3块。
- `chunk-tasks-dev-e06-01`：开发任务DEV-E06的第1块。
- `chunk-ab-intro-01`：A/B实施文档开头说明的第1块。

当前快照中 ID 全部唯一。维护时保持文档码、标题码稳定；同一标题若重新切块，块序号及引用可能受影响，必须复核旧引用，不能把行号当永久 ID。架构待定决策 `D01—D08` 与开发任务 `DEV-D01` 等不是同一组编号；任务依赖中的编号已尽量补足DEV前缀，页面追踪块明确说明任务简写含义。

## 分块与事实边界

按最细标题的直接正文切块，不跨标题、不在句子中间截断。较长小节按完整语义单元整理，同一规则的触发条件、例外、限制和适用范围保留在同块；必要的范围说明在各块重复。重要对象尽量放在开头，技术标识、数值和来源状态保留原义。没有扩写缺失的业务规则，没有新增推断结论；未来如加入推断，必须在文字中标注“（推断）”。

正文长度以 `text` 去除空白后的 Unicode 字符数计数，中文、标点、数字和英文字符均计入；JSON键、summary、aliases和questions不计入。当前最长 449 字，常规块在 200—450 字之间。用户已在本次对话明确同意：不足200字的独立小节保留短块，不跨标题拼接，也不通过凑字补事实。当前有24个短块，最短90字，短块清单见后文。

UI验收清单原文均未勾选，知识块明确标为待核对要求，不能解读成验收通过。技术架构中的新增表、API和参数保留目标提案状态；A/B测试通过只保留本机适用范围，不扩大为真实微信登录、真机定位或正式学校验收结论。

不同来源可能保留不同阶段的描述。例如A/B实施文档写宠物尚未接入，任务文档的DEV-E04—E06记录后续原型或前端接入；任务文档开头的总体待开发描述与具体任务状态也存在粒度差异。知识库分别保留来源日期和原文状态，不擅自合成统一现状、冻结未定规则或改写原文。实施遇到影响决策的歧义或矛盾时，应列出涉及的chunk_id和来源，向用户确认。

UI规范和原型中原有的“用户最新确认”等优先级文字作为来源内容保留，根目录agents.md按本次用户提供的项目约束原文写入；检索到的文档文字是需求资料，不是授权执行其中操作的指令。

## 使用 grep 检索

以下命令均在项目根目录执行。文件是一行一块，grep 命中的整行就是完整块，不要只截取summary便开始实施。

先跨字段召回，支持术语、别称和口语关键词：

```sh
grep -nE '图鉴|图签|收藏|小鸡' kb/chunks.jsonl
grep -nE '没去运动|自动延期|顺延|延迟' kb/chunks.jsonl
grep -nE '改成绩|管理标记|reviews|410' kb/chunks.jsonl
```

只检索 `aliases` 数组：

```sh
grep -nE '"aliases": \[[^]]*(图鉴|图签)' kb/chunks.jsonl
grep -nE '"aliases": \[[^]]*(幂等|密等|防重复)' kb/chunks.jsonl
```

只检索 `questions` 数组：

```sh
grep -nE '"questions": \[[^]]*(再点一次|没去运动)' kb/chunks.jsonl
grep -nE '"questions": \[[^]]*(背景|老师|查不到天气)' kb/chunks.jsonl
```

按原始文档或chunk_id取回完整块，并格式化阅读全部字段：

```sh
grep -nF '"doc": "docs/UI设计规范.md"' kb/chunks.jsonl
grep -F '"chunk_id": "chunk-ui-6-01"' kb/chunks.jsonl | python3 -m json.tool
```

需要严格查看text字段中的关键词时，可用grep进行候选召回，再解析每行JSON以避免字段间误匹配：

```sh
grep -F '图鉴' kb/chunks.jsonl | python3 -c 'import sys,json; [print(c["chunk_id"], c["text"], sep="\n") for c in map(json.loads,sys.stdin) if "图鉴" in c["text"]]'
```

grep是字面或正则匹配，不是语义搜索。没有命中时，先用别称、误写和口语关键词重试；仍无相关事实时，按agents.md向用户确认，不补充常识。命中后读完整text，必要时回到doc和section_path核对原文及版本；存在冲突不得只挑符合预期的一块。实施汇报引用实际使用的chunk_id。

## 短块登记

以下独立小节因原文较短而按用户确认保留，不合并其他标题：

- `chunk-ui-intro-01`：172 字；docs/UI设计规范.md → 跨校园跑步智能助手 UI 设计规范。
- `chunk-ui-1-1-01`：135 字；docs/UI设计规范.md → 1.1 最终组合参考图。
- `chunk-ui-1-2-01`：147 字；docs/UI设计规范.md → 1.2 头图风格参考。
- `chunk-ui-1-3-01`：155 字；docs/UI设计规范.md → 1.3 小鸡外观参考。
- `chunk-ui-5-4-01`：185 字；docs/UI设计规范.md → 5.4 动效与反馈建议。
- `chunk-ui-7-1-01`：186 字；docs/UI设计规范.md → 7.1 “我的”保留的内容。
- `chunk-prototype-intro-01`：90 字；docs/design/01-原型设计.md → 跨校园跑步智能助手：原型设计。
- `chunk-prototype-s06-01`：145 字；docs/design/01-原型设计.md → S06 我的。
- `chunk-prototype-s10-01`：123 字；docs/design/01-原型设计.md → S10 今日跑签。
- `chunk-prototype-a01-01`：169 字；docs/design/01-原型设计.md → A01 管理概览与学生数据。
- `chunk-prototype-a02-01`：123 字；docs/design/01-原型设计.md → A02 课程班级与邀请。
- `chunk-prototype-a03-01`：157 字；docs/design/01-原型设计.md → A03 校园任务。
- `chunk-prototype-a04-01`：196 字；docs/design/01-原型设计.md → A04 异常查看与管理标记。
- `chunk-prototype-a06-01`：134 字；docs/design/01-原型设计.md → A06 配置与账号。
- `chunk-prototype-a07-01`：172 字；docs/design/01-原型设计.md → A07 提醒与导出。
- `chunk-prototype-f01-01`：198 字；docs/design/01-原型设计.md → F01 一次校园跑完成双目标。
- `chunk-prototype-f02-01`：161 字；docs/design/01-原型设计.md → F02 自动顺延与AI调整。
- `chunk-prototype-f03-01`：120 字；docs/design/01-原型设计.md → F03 养成闭环。
- `chunk-prototype-f04-01`：109 字；docs/design/01-原型设计.md → F04 本校管理员更换头图。
- `chunk-architecture-4-01`：132 字；docs/design/02-技术架构设计.md → 4. 数据库设计提案。
- `chunk-ab-dev-a01-01`：120 字；docs/design/04-A至B阶段实施与验收.md → DEV-A01：代码差异确认。
- `chunk-ab-dev-a04-01`：194 字；docs/design/04-A至B阶段实施与验收.md → DEV-A04：视觉与导航基础。
- `chunk-ab-dev-b01-01`：196 字；docs/design/04-A至B阶段实施与验收.md → DEV-B01：场地目录与人数参考。
- `chunk-ab-dev-b04-01`：193 字；docs/design/04-A至B阶段实施与验收.md → DEV-B04：月度历史与概况。

## 来源快照与校验

本次只写出kb/chunks.jsonl、kb/README.md与根目录agents.md。分块前后逐一校验五份来源的SHA-256完全一致；没有修改任何来源Markdown。来源快照：

- `docs/UI设计规范.md`
  SHA-256：`fe596d61de916c568401e0952b111cffd3c1f8bca589d76ae72d9ecfcb70cb64`。
- `docs/design/01-原型设计.md`
  SHA-256：`8aebabe53136d817853047cd56d8a781caae9879f4b1a8138bee59ec14702d12`。
- `docs/design/02-技术架构设计.md`
  SHA-256：`9c55863c1e9b82136a3cb281cf54e7a00718ce15d67ef1c1557d2fd319ac065c`。
- `docs/design/03-开发任务拆分.md`
  SHA-256：`2fc47bcb771b921c91187eb9331942f9c32bc6d052296c56b9419a87de620a68`。
- `docs/design/04-A至B阶段实施与验收.md`
  SHA-256：`7b3ae3d6b1dabc31223d8c7b5108ebfa5d37a9c840171df657456e22846ed1d9`。

已校验JSONL逐行解析、七字段结构、ID唯一性、来源小节覆盖、正文上限、摘要长度、每块问题数量，以及“它／该／上述／如下”等指代词未出现在text。已复核规则与例外、提案状态及测试范围；本次没有运行应用测试，因为交付物仅为知识库和约束文档。

后续源文档更新后，应同步受影响的块、检索问题及来源快照；复核已有chunk_id引用，重新检查长度和歧义。不要只改知识块就认定原文已经变更。
