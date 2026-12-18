# Coding Agent 工程升级方案

本轮基线为 `8273078176e35764879b7394b7bd8d528932c368`。范围覆盖 RinCode 作为 Coding Agent 的能力；选材只参考简历中的 RinCode，不涉及其他项目。以下是实施计划，完成状态与实测结果另行记录，不预填收益。

## 四条主线与验收

| 主线 | 用户价值 | 本轮实现 | 验收 |
| --- | --- | --- | --- |
| 可靠执行与协作 | 委派任务遵守原有工具限制，工具批次内读并发、写串行 | 主子共用 ToolRegistry 的禁止规则、子调用复用批量执行合同、有效 deadline | 直接调用、动态注册、工具代理和子任务均不能扩大工具名权限；批次内读并发/写串行 |
| 长任务连续性 | 关闭时取消并等待已知子任务清理，重启后能核对任务现场 | 子任务持久记录、级联取消与关闭排空、明确中途退出/结果交付状态、结构化结束原因 | 排队/运行/关闭取消；重开记录；不自动重放不确定写操作；耗尽不记作完成 |
| 上下文工程与效率 | 长工具链遵守预算，最新用户要求和调用配对不丢失 | 共享请求预算函数；最终组装与实际调用前检查；记录裁剪依据；稳定请求不改写 | 超长 system/user/schema 明确拒绝；旧历史按完整块裁剪；输入历史不变；stream/retry/fallback覆盖 |
| 评测驱动优化 | 改进是否有效由代码产物与回归结果决定 | 编码维护任务集，冻结计划，offline/live/verify，基线/候选源码身份及原始回执 | 原实现失败、有效补丁通过、作弊失败；usage不全禁成本结论；篡改/缺失证据拒绝回放 |

主子代理的推理循环保留各自用途，本轮先统一授权、预算、工具执行和生命周期合同。持久记录提供核对与中断识别，不承诺任意外部副作用 exactly-once，也不自动恢复已失去现场的写操作。

工具批次的执行顺序不等于跨 Agent 的全局事务隔离。取消并等待清理，也不能保证已启动且不可协作取消的外部副作用可以无痕撤回。

## 实施顺序

1. 冻结基线，阅读现有实现，运行原有确定性测试。
2. 并行实现上下文预算、子任务执行合同与维护评测；统一由主任务完成运行时/RPC/前端接线。
3. 定向回归后运行完整确定性测试；与基线已存在失败区分。
4. 同一评测器对基线与候选回测；真实模型评测按冻结调用、费用和时限预算运行，离线回放重算结果。
5. 审阅代码和证据，更新能力边界与开发者文档。简历指标只引用此次实际产物，不直接继承旧数值。

## 评测层次

- 契约测试：授权、超时、取消、终态、预算、工具配对。
- 集成与故障测试：实际 RuntimeAssembly/Spine/AgentLoop 的行为，持久任务中断和关闭。
- 编码任务：配置兼容、代码检索/路径、编辑正确性、工具错误、会话数据和异步清理等独立维护问题；验收程序独立于 Agent 回答。
- 对照回测：固定 suite、模型、指令和预算，记录真实源码版本/工作树摘要；保留失败、超时、基础设施错误与未知 usage。
- 消融与发布：上下文裁剪等策略需要质量不退化才能主张效率收益；小样本试运行仅说明探索性结果。

## 边界

本轮优先交付完整可运行的合同与评测闭环。全面插件化、递归 Agent Teams、任意自动自修改、通用分布式工作流不作为验收前提。代码检索、编辑、终端、MCP、安装和 UI 沿现有能力进行回归，发现相关断点再做必要修改。

## 配置与恢复入口

`agents.defaults.subagent_max_iterations` 默认为 15，`subagent_timeout_seconds` 默认为 900 秒；父级 `disabled_tools` 对子任务同样有效。子任务并发数与每会话启动速率继续使用原配置。

RPC `session.tasks({"session_key":"tui:...","limit":100})` 返回本会话的持久任务状态和结果。`queued/running` 表示等待/执行，`completed/exhausted/failed/cancelled/interrupted` 分别表示推理正常结束、预算耗尽、失败、取消或进程中断。任务推理结束仍不证明代码通过验收。`delivery_state=submitted` 只证明已提交回注；没有出口送达回执时不写成 `delivered`。`requires_reconciliation=true` 表示必须核对文件与外部操作结果，查询不会重新执行任务。

`turn.cancel` 同时处理本会话的子任务，即使父 Turn 已结束。Runtime 关闭会拒绝新子任务并等待已有任务清理。SQLite 记录保留在 runtime state 目录；只读查询不会重新激活任务。

## 复现方法

确定性契约回测使用受控 Provider，检查实际旧/新 checkout，不调用模型 API，也不报告模型质量：

```sh
python -m benchmarks.rincodebench.runtime_contract_replay \
  --source-root /path/to/checkout --output /path/to/new-replay.json
```

维护评测的离线预检检查六组任务的原始失败、有效修复通过以及篡改拒绝：

```sh
RINCODE_ENGINEERING_OUTPUT=.rincode/evidence/engineering-preflight make rincodebench-engineering-preflight
RINCODE_ENGINEERING_OUTPUT=.rincode/evidence/engineering-preflight make rincodebench-engineering-verify
```

真实模型试运行先用 `engineering_campaign --mode plan` 冻结源码、模型、任务、定价快照和调用上限；`--mode live --execute-live --plan ...` 才派发请求。每次使用新的输出目录，保留失败、超时和计量缺失；`--mode verify` 从候选代码重新执行独立验收。具体 CLI 参数以 `python -m benchmarks.rincodebench.engineering_campaign --help` 为准。

这些任务是小型合成维护案例，适合做 smoke gate 与计量链路校验。用于正式发布的质量结论仍应扩展到有来源的真实仓库 issue、未参与策略调优的 held-out 任务、多次运行和同预算配对统计。不能用这六题宣称达到 SWE-bench 水平，或证明强于其他 Coding Agent。

## 候选保留与回滚

`engineering_campaign --suite development` 使用六项维护任务；`--suite holdout` 使用另外六项从 RinCode 原源码摘取、注入缺陷的任务。后者在 plan 中保存原 commit、函数、源码 SHA 与必要的契约适配说明。两套 fixture 身份分别冻结，verify 按 plan 的 suite 重建评分；不能通过重贴任务标签交换评分器。先冻结候选策略，再接入 holdout，确认期间不修改提示、题目和晋升门槛。

`benchmarks.rincodebench.engineering_decision.decide_engineering_holdout` 接受两臂各三个 `trials.json` 对象。它要求每轮六个相同任务、完整运行与调用计量，以“独立验收通过且 status=completed”为有效交付；仅产物正确、但调用耗尽的任务不算有效交付。每个任务的三次交付数都不得下降，原版至少有一次有效交付，再满足下列任一条件才返回 `retain`：

- 交付总数至少增加两次，至少两个任务改善，单位交付调用和费用都不增加。
- 交付总数相同、产物验收数不降，单位交付调用至少减少 15%、费用不增加，且至少四个任务的调用数下降。

其余情况返回 `rollback`，并保留逐任务比较、原始计数和原因。缺失或非法调用记录同样拒绝晋升。费用包括失败试跑；不同方案必须同模型、同预算、同运行配置，运行前预留完整下一轮的最坏费用。三次重复仍是小样本，门槛是工程决策规则，不代表已证明总体统计优势。

运行协议、开发选择、全部失败和回滚补丁应与回执一起归档。若候选未通过，只撤回该候选引入的变更；已由独立故障回测证明有效的缺陷修复另行判断，不能用它们替代编码质量或效率的提升证据。

验收可重放不等于题目有效：隐藏检查中的业务要求必须能从公开需求、已有接口或 public 示例推导。原 holdout v1 的 cron 题漏公开了精确 warning 文案，该版确认结果已撤回质量判断资格；v2 在题面和 public 中补全协议，未降低 hidden 验收。旧回执及评分器归档保留，不用修改后的题目重贴旧模型结果。短任务集关闭了 Memory、MCP 和子代理，也不能用于判断这些机制或长上下文架构的收益。

## Curator 归档引用合同

`include_archive_refs` 现在将当前 manifest 的精确引用映射到本会话原始消息，补足最近 user 起点和工具调用/结果配对。它不读取引用路径，不从归档文件恢复已经删除的会话。未知或其他会话引用会拒绝计划；引用内容放不下也会拒绝并允许重试，不能裁成空内容后报告成功。普通消息 ID 选择沿用已有行为。

引用选中的消息在 Curator 裁剪和最终请求预算守卫中均受保护。验收须检查最终 `Segment.history` 和模型消息正文，不能只检查 trace 中是否记录了引用。对应回归为 `tests/test_curator_archive_refs.py`；这项确定性修复不代表已验证模型编码质量提升，也不是完整 RLM。现有独立 `curator_retrieve_archived` 的磁盘访问规则未随此项改变。

## 对标与前沿工作的落点

Pi 的小核心和明确工具执行顺序启发本轮复用现有 Registry；DeepSeek Harness 的模型输入投影与不可覆盖拒绝规则对应请求副本和统一禁用合同；Claude Code 的长任务工作流、Codex 的 Turn 生命周期启发持久现场、可继续的停止状态与客户端协议。这里比较机制，不声称做过五产品同题质量排名。

可继续实验的方向包括 [GEPA](https://arxiv.org/abs/2507.19457) 的轨迹反馈优化、[ACE](https://arxiv.org/abs/2510.04618) 的增量经验管理、[RLM](https://arxiv.org/abs/2512.24601) 的按需证据访问，以及[多代理扩展规律](https://arxiv.org/abs/2512.08296)讨论的任务分解与协作成本。本轮交付了这些实验需要的预算、状态和验收底座，没有把基础裁剪包装成完整实现上述算法。下一阶段只有在独立验收质量不退化、搜索与辅助调用成本完整计入后，才推广候选策略。
