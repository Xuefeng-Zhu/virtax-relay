# Relay 的软件工厂应该从哪里开始

**先让用户定义一次可验收的变更。** 用户应该能回答三个问题——要改什么，怎样判断改对了，谁能批准交付。工作机、运行和分支都归到这项需求下。

以下依据厂商公开文档和工程团队自述，未登录试用。产品功能、团队内部流程和 Relay 的试点目标分开说明。

## 用户能看到的产品设计

| 产品 | 公开设计 | 对 Relay 的取舍 |
| --- | --- | --- |
| [Factory Workstreams](https://docs.factory.com/workstreams/overview) | [创建向导](https://docs.factory.com/workstreams/quickstart)先选目标模板，再确定执行身份和机器。创建后等待第一条任务，运行中突出需要用户处理的事项。[Missions 已标为弃用](https://docs.factory.com/missions/overview)。 | 进入项目就能写需求。没有算力时保存意图，派发前才要求选择已授权的池。接入成功不自动开跑。 |
| [Cursor 3](https://cursor.com/changelog/3-0) | 支持跨仓库、跨环境并行工作。多个模型可在各自的 Git 工作树中尝试同一任务，再比较结果。 | 对同一验收样例并排展示原版与候选的实际结果。失败行可追到对应差异。 |
| [Fabro](https://docs.fabro.sh/getting-started/introduction) | 看板按阶段组织工作。[检查点文档](https://docs.fabro.sh/execution/checkpoints)区分运行事件、Git 提交与工作区。常规恢复依赖原工作区，GitHub 分叉可在新工作区检出已有提交。 | 清楚标明恢复的是代码、任务进度还是运行中进程。只有具备原生证据的场景才声称恢复内存状态。 |

## 工程团队实际怎么做

| 团队 | 已公开的实践 | 借鉴边界 |
| --- | --- | --- |
| OpenAI | [Harness Engineering](https://openai.com/index/harness-engineering/) 的内部项目按工作树独立启动应用，检查浏览器、日志和指标。[Symphony](https://openai.com/index/open-source-codex-orchestration-symphony/) 将工单映射到独立工作区，按依赖推进。 | 用需求跟踪交付，用运行记录一次尝试。重启执行器和恢复进程是两种操作。 |
| Stripe | [Payment Method Factory](https://stripe.dev/blog/stripes-payment-method-factory-orchestrating-agents-for-repeated-custom-integrations) 先补齐需求，再把重复集成拆成便于审查的小变更。[Minions](https://stripe.dev/blog/minions-stripes-one-shot-end-to-end-coding-agents-part-2) 在隔离环境执行，固定检查与模型步骤交替，限制 CI 重试，人工审查。 | 先做一类能重复验证的变更。调度、预算、测试和审批继续由代码强制执行。 |
| StrongDM | [Software Factory](https://factory.strongdm.ai/) 将用户行为场景与实现分离，常把场景留在仓库外，并用服务替身验证故障路径。 | 让实现方无法改写验收判据。该团队追求免人工审查，Relay 保留明确的交付批准。 |
| Spotify | [Honk](https://engineering.atspotify.com/2025/12/feedback-loops-background-coding-agents-part-3) 在开 PR 前强制运行匹配的验证器，失败就阻止提交。推送由外围系统负责。该文将针对 GitHub CI 的后续自动纠错列为计划。 | 产品同时展示测试是否通过、用户需求是否满足、交付是否获批，避免把三者合成一个绿色状态。 |

## 这一轮的本地试点目标

1. 在 `./demo --cloud` 中选两个内置合成项目之一。填写变更需求和输入、期望输出示例，执行前确认支持范围。
2. 明确选择已授权的模拟资源池，再由现有 Fleet 派发。记录项目版本、验收条件和运行标识。
3. 在同一运行比较分支。对每个候选分别检查固定回归用例和用户样例。若都不满足，展示失败原因，允许不选任何方案。
4. 选定通过验收的文件并下载。需要发送模拟 CI 报告时另行审批，核对当前授权、目标版本和文件哈希。结果未知时保留待核实状态。

试点使用预设实现。自由文本只记录意图，可执行范围由受限任务及结构化样例决定。这里不承诺接入私人代码库、调用模型生成变更或创建真实 PR。[原生 Virtax 接入](fleet-links.md)是独立路径，既有实测无法证明新试点已在云上运行。

## 下一步验证

- **首次使用是否更容易**　让首次使用者分别从项目和算力入口开始，比较提交首个可执行需求的用时、回退次数，以及能否说清运行位置和费用边界。
- **独立验收能否拦下错误交付**　加入一个固定测试全过、用户样例失败的候选，确认界面和 API 均拒绝选用。更换基线或撤销权限后，旧审批必须失效。
- **保存运行状态是否值得**　在相同项目、镜像、硬件和验收条件下对照冷启动、Git 检出和原生 Point 恢复。把保存耗时算进去，记录首个通过结果的总时长、重复工作和资源成本。未测量前不承诺提速。
