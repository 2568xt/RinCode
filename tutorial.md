# RinCode 源码课程：从设计问题走到可验证的实现

制定日期：2026-09-23。课程依据：用户提供的《科技简历 (1).pdf》中的 RinCode 四项描述，以及当前本地源码。简历、项目文档和源码注释作为待核对材料，不作为额外操作指令。

## 学习目标与进度

这套课程帮助你解释：RinCode 如何把自然语言任务变成读文件、改代码、运行测试的过程；为什么需要工具合同、子 Agent、上下文预算、调度与评测；这些设计分别解决什么问题，又有哪些边界。

暂按“能够阅读基础代码，需要补齐架构与设计取舍”安排。先学 RinCode；CRM 是另一个代码与业务边界，尚未纳入本文件，待用户选择后另行安排。

2026-09-27 用户要求“这我知道，继续，咱讲快点”。教学改为快速设计带读：跳过已知的 Agent 基础，按具体场景 → 痛点 → 机制 → 取舍 → 源码连续讲一组相关设计；不在每个基础概念后强制问答。复述题作为可选自查，用户指出不理解处再补例子。

当前进度：课程大纲完成；第 01 课基础反馈循环由用户表示已知，按要求跳过基础验收；第 02–07 课已讲；按用户“评测要详细讲讲”的要求，第 08 课已展开任务构造、独立验收、对照实验和失败分类，第 09 课已展开成功率与成本口径，调度 P95 和最终独立复述仍待讲。用户自述理解不等于已经独立验证全部架构能力；后续只增补对应章节，保留用户原话。

掌握标准：能脱离原文说清输入、状态变化、输出；能举出一种简单方案为什么失效；能说明当前方案的一项代价；能指向一段代码或一个测试说明如何验证。看完文档或看到测试通过不等于已经掌握。

## 源码版本与事实边界

- 代码目录：`/Users/yuanzilin/Downloads/pico/projects/rincode-harness`。
- Git HEAD：`8273078176e35764879b7394b7bd8d528932c368`；分支：`codex/rincode-engineering-eval-20260922`。
- 课程按 2026-09-23 **当前工作树**编写。仓库已有未提交修改，包括主循环、工具注册表、子 Agent、上下文、调度和 RPC；请求预算、子任务存储及新评测文件也尚未提交。不能只凭 HEAD 或包版本 0.1.7 把它们认定为已发布能力。
- 本次只新增课程文件，未改动这些预存实现。行号是阅读起点，后续以符号定位和实际实现为准。
- “源码事实”表示可以定位的行为；“设计分析”表示从约束解释机制价值，不冒充作者历史决策；“历史实验”不冒充当前版本实测或生产收益。
- 个人职责、上游来源及独立完成范围不由源码推断；课程不替用户生成个人贡献履历。

前置知识按需补：Python 函数和对象、字典与 JSON、异常、`async/await`、Task、Semaphore、请求与响应。先学用途，再读实现，不单独堆一整套基础课。

本次覆盖：从 TUI/RPC 到主循环的代表性入口、工具与 MCP 边界、子任务回传、会话存储、上下文与缓存、调度取消、RinBench 及指标解释。

暂不展开：桌面/TUI 组件逐项渲染、各聊天渠道适配器、OAuth、模型路由算法、完整插件系统、自动演化、外部 Memory 后端内部实现、OS 级 Sandbox 实现。没有在当前目录验证的外部服务，停在接口边界。

## 课程地图

| 课号 | 核心问题 | 简历对应 | 学完应能做到 |
| --- | --- | --- | --- |
| 01 | 一句“帮我修复 bug”怎样变成实际动作？ | 项目整体 | 画出模型—工具反馈循环，分清轮次、模型调用和任务验收 |
| 02 | 模型给出的工具调用怎样可靠执行？ | 工具编排 | 解释参数、超时、错误、读写顺序、MCP 与路径边界 |
| 03 | 委派子任务后，怎样收回结果而不失控？ | 子 Agent 协作 | 区分启动、执行完成、结果重注入和用户收到 |
| 04 | 对话越来越长，怎样保留有用事实？ | 上下文管理 | 区分持久历史和请求窗口，解释成对保留工具消息 |
| 05 | 怎样控制请求大小并复用稳定前缀？ | Token 预算与缓存 | 解释预算守卫与供应商缓存的职责和差别 |
| 06 | 一个后台慢任务为什么不该拖住所有用户？ | 任务调度 | 解释会话 Lane 与前后台池分别解决的冲突 |
| 07 | 点击停止后，什么才算真正结束？ | 取消与清理 | 沿取消传播说明名额、Future、通知和 UI 槽位的归属 |
| 08 | Agent 说完成了，怎样判断它真的做对？ | RinBench | 从文件/工具回执形成独立验收，保留失败结果 |
| 09 | 简历中的成功率与 P95 究竟证明什么？ | 评测与响应指标 | 复算统计口径，区分机制证据、指标和外推边界 |

以下路径除特别说明外均相对本源码目录；`../../docs/` 指外层 pico 工作区的证据材料。

## 01 一句请求怎样变成实际动作

状态：**已展开，待学习验收**。当前对话先讲 01.1，其余部分作为后续带读材料。

### 01.1 先看一个具体场景

用户说：“帮我修复订单金额计算错误，并运行相关测试。”这是教学示例，不是已运行的真实修复记录。

如果程序只是把这句话发给模型并显示回答，模型可能给出一个合理建议，但运行时还没有据此读到当前文件、应用补丁或得到测试结果。我们需要让模型基于实际环境返回的结果继续决定下一步。

先分清三个角色：

| 角色 | 本次负责什么 | 不能据此推断什么 |
| --- | --- | --- |
| 模型 | 根据当前输入，生成文字或带参数的工具调用请求 | 生成 `read_file` 请求不等于文件已经读取 |
| 运行时 | 组装输入、执行工具、记录结果、控制循环和生命周期 | 正常退出不等于补丁满足所有需求 |
| 工具及验收 | 工具实际读写或运行命令；验收检查产物和条件 | 一条成功工具回执不等于整个任务完成 |

这里的“模型调用”是一次请求模型；“Turn”是运行时处理一条请求的一轮工作，可以包含多次模型调用；“用户任务”还可能跨多个 Turn 才完成。

一种**可能发生**的轨迹是：模型请求读文件 → 运行时读取并回填内容 → 模型请求修改 → 工具实际修改 → 模型请求运行测试 → 回填测试失败 → 模型调整补丁 → 再次测试 → 模型总结。工具顺序由模型和结果共同决定，源码没有写死必须走这一条轨迹。

**设计分析：**保留这个反馈循环，是为了让后续决策有真实环境证据；代价是每轮工具和模型调用都会增加等待、Token 消耗和失败机会，因此后面需要预算、超时、取消和验收。

### 01.2 先拿到整条路线

代表性入口选择 TUI/RPC，不混合 CLI 或其他渠道的专用流程。

```text
用户发送内容
  → turn_send 校验并构造 TurnRequest
  → Scheduler.submit 按 conversation 交给 Lane
  → Lane 取得对应来源的并发名额
  → TuiTurnRunner.run
  → AgentLoop.run_turn → _process_message
  → 读取 Session，组装本次模型输入
  → _run_agent_loop
       ├─ 有 tool_calls：记录调用 → 执行工具 → 回填结果 → 再调用模型
       ├─ 有可用最终正文：结束循环
       └─ 错误 / 预算耗尽：走对应错误或未完成路径
  → 正常或耗尽收尾路径保存本轮消息和状态
  → Lane 发送终态；TUI 排好事件顺序并清理活动记录
```

`turn_send` 返回 `{accepted: true}` 与后台任务完成是两个时刻；正常路径通过事件持续传回结果。该入口也有接收后发错误事件的分支，不能只看 accepted 判断已经执行。

必读顺序：

1. `rincode/tui_rpc/methods/turn.py:144`，`turn_send`。输入：用户内容和会话标识。下一步：构造 `TurnRequest` 并调用 `Scheduler.submit`。输出：请求关联信息及接收回执；实际结果后续通过事件返回。
2. `rincode/spine/scheduler.py:462`，`Scheduler.submit` → `Lane.submit` → `Lane._run_worker` → `Lane._run_turn`。输入：TurnRequest。下一步：会话排队、来源池、runner。输出：可等待/可取消的 Handle 和后续终态。
3. `rincode/tui_rpc/spine.py:93`，`TuiTurnRunner.run` → `rincode/agent/loop/main.py:2170`，`AgentLoop.run_turn`。输入：获得执行机会的 Turn。下一步：准备工具连接，再调 `_process_message`；输出事件并返回结构化 TurnOutcome。
4. `rincode/agent/loop/main.py:1788`，`_process_message` → `_assemble_context_messages` → `_run_agent_loop`。输入：当前内容和会话。下一步：读历史、组装窗口、迭代。输出：最终内容、消息和状态；本轮消息经 `_save_turn` 与 `SessionManager.save` 保存。
5. `rincode/agent/loop/main.py:1270`，`_run_agent_loop`。重点读 1442 的工具分支、1527 的 `execute_many` 和 1535 的结果回填。下一步：将更新后的 messages 再交模型，或者进入终止分支。
6. `rincode/agent/context/builder.py:338`，`ContextBuilder.add_tool_result`。输入：调用 ID、工具名和结果。输出：带关联 ID 的 tool 消息；结果按不可信数据包裹，供下一次模型调用使用。

### 01.3 抓住四个真正发生的动作

第一，模型看到的是组装后的消息窗口和可用工具定义。`_assemble_context_messages` 委托当前 `ContextAssembler`；不是让模型自动拥有整份磁盘历史。预算和选择细节留到第 04–05 课。

第二，模型返回 `tool_calls` 时，运行时先记录 assistant 发起的调用，再转成 `ToolInvocation`。`ToolCallRequest` 只是请求对象，尚未执行；读文件的实际行为在 `ReadFileTool.execute` 等具体工具中。

第三，运行时调用工具并回填观察结果。主循环中的关键短片段是：

```python
executions = await self.tools.execute_many(
    invocations,
    on_start=_tool_started,
    on_complete=_tool_completed,
)

for tool_call, execution in zip(response.tool_calls, executions, strict=True):
    result = execution.result
    messages = self.context.add_tool_result(
        messages, tool_call.id, tool_call.name, result
    )
```

结果进入 `messages` 后，while 循环才能在下一次模型请求中带上它。假如省略回填，即使工具已经执行，模型下一步也缺少实际结果；例如无法基于“文件不存在”修正路径，或基于测试失败修改方案。

第四，最终回复和执行状态分别记录。正文告诉用户发生了什么，结构化状态供调度和界面判断本轮为何结束。不能靠搜索回复里的“完成”来判断控制流。

### 01.4 重要分支不能讲成同一次运行

| 发生位置 | 条件 | 实现中的去向 |
| --- | --- | --- |
| RPC 入口 | 会话已有 pending/running 工作 | 当前 TUI 入口拒绝新发送；底层排队策略另见第 06 课 |
| 模型响应 | 有工具调用 | 执行、回填，再迭代；执行失败也可以作为反馈 |
| 模型响应 | 无工具调用且得到可用正文 | 保存回复并结束；这不是独立代码验收 |
| 模型响应 | Provider 错误 | 记录错误并向上层失败路径传播；不是普通成功回复 |
| 循环预算 | 达到最大迭代数且还未形成最终回答 | 尝试禁用工具的收尾；内部标记 interrupted，传到 Spine 时映射为 exhausted |
| 执行中 | 收到 CancelledError | `run_turn` 取消所属会话子任务并继续抛出；Lane 负责取消终态，见第 07 课 |

空响应恢复和上下文溢出另有有界处理，不在第一小节展开。生成收尾说明只改善用户可见性，不会把未完成状态改成完成。

### 01.5 为什么这样分层

以下是基于现有实现的设计分析：

- 把模型调用与工具执行分开：模型擅长提出动作；参数是否合法、路径是否允许、多久超时由程序检查。代价是需要维护工具定义与执行合同。
- 把主循环与调度分开：循环关心下一步做什么，调度关心哪个会话何时能运行。两者解决不同问题；代价是多了一层请求和事件协议。
- 把持久历史与请求窗口分开：会话需要保存可追溯内容，模型输入受长度限制；代价是需要选择历史并保护消息结构。
- 把运行结束与验收通过分开：模型停止调用工具不能证明修复正确；代价是要设计独立检查和评测用例。

### 01.6 收尾复述与证据

用“读取金额计算文件，发现测试失败，再修改”的例子复述：请求由谁接收、模型第一次提出什么、谁真正操作文件、结果放在哪里、下一次模型为什么能调整、正常退出之后还需要什么来判断修复正确。

选读验证：`tests/test_agent_loop_stream.py` 检查模型流与工具调用片段；`tests/test_agent_loop_max_iter_synthesis.py` 检查耗尽收尾和历史保存；`tests/test_spine_runner.py` 检查运行结果协议。

暂缓：工具校验/并发实现交第 02 课；子任务交第 03 课；上下文交第 04–05 课；Lane/取消交第 06–07 课；业务验收交第 08 课。

**本轮只回答这一题：如果工具已经读完文件，但运行时没有把读取结果加入下一次模型请求，会出什么问题？请用“模型知道什么、运行时做了什么”来解释。**

用户反馈（2026-09-27）：“这我知道，继续，咱讲快点”。据此跳过本节基础题，继续第 02 课；未记录成通过全部第一课的独立验收。

## 02 模型给出的工具调用怎样可靠执行

状态：**已展开，快速带读**（2026-09-27）。可选自查：为什么工具描述、参数校验和权限校验不是同一件事？为什么不能简单把所有调用放进 gather？

主链：模型 tool_calls → invocation → Registry 查找/禁用检查 → 参数转换与校验 → 工具执行 → 成功/失败结果 → 回填上下文。

必读顺序：

1. `rincode/agent/loop/main.py:1458`，`AgentLoop._run_agent_loop`：输入工具请求，构造含 session/call ID 的 invocation，下一步交 Registry，输出有归属的调用列表。
2. `rincode/agent/tools/registry.py:111`，`ToolRegistry.execute`；`rincode/agent/tools/base.py:113`，`Tool.cast_params`、`validate_params`：输入名字/参数，检查并调具体工具；输出结果或错误反馈。Schema 校验只覆盖实现支持的子集，不代表完整业务合法性。
3. `rincode/agent/tools/registry.py:192`，`execute_many`：输入一批调用，连续 READ 且 concurrency_safe 的段并行，其他调用形成顺序屏障；返回保持输入顺序的结果。取消时处理兄弟任务。
4. `rincode/agent/tools/filesystem.py:17`，`_resolve_path` → `ReadFileTool.execute`：输入路径，resolve 后检查允许根，再实际读文件；输出文本或错误。Shell 的 `ExecTool._check_workspace_restriction` 是另一条尽力检查，不能当 OS 沙箱。
5. `rincode/agent/loop/main.py:919`，`AgentLoop._connect_mcp`：注册阶段的扩展支线；连接 MCP 并把工具接入注册表。远端执行边界后续按 MCP wrapper 的实际绑定带读，不将远端业务权限归给本地 Schema。

重点推演：“读 A、读 B、写 A、读 A”为什么只能按段并行；局部批次串行不保证多个 Agent 对同一文件绝无冲突。路径限制需要相应配置，不能仅因存在 `_resolve_path` 就称所有工具已强隔离。

选读验证：`tests/test_tool_registry_execution.py` 的顺序屏障与取消兄弟任务测试；`tests/test_tool_registry_timeout.py` 的取消传播测试。

暂缓：子 Agent 工具子集归第 03 课；全局任务并发归第 06 课。

### 02.1 统一入口，把共同规则放在每次调用都会经过的位置

场景：Agent 同时接入文件、Shell、Web 和 MCP 工具。如果主循环为每种工具单独写分支，参数转换、禁用检查、超时、失败标记就容易重复或遗漏。

当前链路是 `_run_agent_loop` 创建 ToolInvocation → `ToolRegistry.execute_many` 排序 → `execute_invocation` 计时 → `execute` 查找实现、检查禁用、转换/校验参数 → `tool.execute_with_context`。

设计分析：主循环依赖稳定的工具协议，新增具体工具不用再新增一套主循环分支；横向执行规则在 Registry 收口，业务权限仍由具体实现负责。只有前端隐藏或删除定义不够，后续动态注册、嵌套代理调用仍可能碰到该名字，所以执行时也检查 disabled 集合。

这不是保证模型永远生成合法参数。模型输出允许出错，执行入口负责拒绝不合法调用并给出可用反馈。

### 02.2 并发依据是副作用声明，顺序屏障保留读写依赖

假设同一批调用为“读 A、读 B、写 A、读 A”。所有调用全部串行会放弃可重叠的等待，全部并发则可能让最后一次读取发生在写入之前。

`_is_concurrency_safe` 的实际条件是工具存在、`effect is READ` 且 `concurrency_safe`。`execute_many` 只合并连续满足条件的调用，默认每批最多四个；WRITE、EXECUTE、未知能力以及其他未声明安全的调用顺序执行，形成屏障：

```text
[读 A，读 B] → 等待这批结束 → 写 A → 再读 A
```

`_execute_parallel` 用 gather 收集结果，返回顺序与输入顺序一致，主循环再按 tool_call_id 回填，不能按完成快慢把结果配错请求。

设计取舍：当前规则是保守的能力声明和顺序屏障，没有建立完整的文件依赖图；即使两个写操作针对不同文件，也不会因此自动并发。范围仅是该批调用，不是所有会话/子 Agent 共享的全局文件锁。

另一个实现边界：async 函数并不自动让其中的同步 I/O 并行。当前 ReadFileTool.execute 直接调用同步 `read_text`，所以“允许安全工具并发”不能被说成“所有真实磁盘读取都实现并行提速”；收益取决于工具内部是否存在可重叠的等待。

### 02.3 业务失败、超时与取消分别处理

普通执行返回 `ToolResult`，保留可给模型看的文本和程序读取的 failed 标记。缺参、工具不存在、异常以及一般工具超时都能成为失败结果；主循环把它们加入工具消息，让模型下一步换参数或方法，而不是由 Registry 自动无条件重试。

超时：非 blocking_interaction 工具使用自身上限或默认 300 秒，通过 wait_for 控制等待。等待人类交互的工具不套这条默认上限。超时不能证明已经发生的外部副作用已回滚，所以写操作不应仅因超时就盲目重试。

取消：CancelledError 保持控制信号语义，不能转为普通失败文本后让循环继续工作。并行批次遇到向外传播的异常/取消，会取消尚未结束的兄弟任务，再等待回收。一个工具正常返回 failed=True，并不会触发这条整批取消路径。

### 02.4 参数合法与资源允许访问是两层检查

`path` 是合法字符串，仍可能指向工作区之外。文件工具在执行前 expanduser、拼接 workspace、resolve，再验证最终路径是否位于 allowed_dir 内；resolve 后检查能覆盖直接的 `..` 和符号链接绕行。是否限制取决于是否配置 allowed_dir。

Shell 可产生复杂副作用，当前文本/目录检查是尽力限制，不能等同于 OS 级沙箱。Registry 的参数门禁也不会替远端 MCP 服务完成租户授权。

### 02.5 用一批调用串起来

“读 A、读 B、写 A、读 A”先进入统一 Registry，根据能力声明分组；前两项收齐后才写，写结束后再读，结果按调用顺序和 ID 回填给模型。若写入返回普通失败，框架仍按批次规则处理后续调用，模型之后看到失败再决定是否修正；这不是有回滚能力的事务。如果用户在并行读取期间取消，则沿 CancelledError 传播并回收本批未结束任务。

可选复述：解释为什么当前实现可以描述为“连续安全读并发、写操作作顺序屏障”，却不能描述为“所有 Agent 修改文件都不会冲突”。本节不强制等待回答后才能继续。

本次验证：重新阅读当前 Registry、执行类型、文件工具与相关测试源文件；仅更新教学内容，未修改代码、未重跑此前通过的测试。

## 03 委派子任务后怎样收回结果

状态：**已展开，快速带读**（2026-09-27）。可选自查：spawn 返回 started 后主 Agent 已经拿到答案了吗？结果如何回到正确会话？

主链：主模型调用 spawn → 登记并返回启动回执 → 子任务排队/运行 → 子循环产生终态 → 保存结果 → SUBAGENT Turn 重入原会话 → 主 Agent 处理结果。

必读顺序：

1. `rincode/agent/tools/spawn.py:89`，`SpawnTool.execute`：输入子任务与隔离的会话上下文，下一步调 manager，输出启动回执。`_SpawnOrigin` 使用 ContextVar 避免共享工具路由被另一会话覆盖。
2. `rincode/agent/subagent/manager.py:132`，`SubagentManager.spawn`：输入任务、原会话，检查限流并登记后台 Task，输出 started；done callback 清理运行索引。
3. 同文件 `:194`，`_run_subagent` → `_run_subagent_inner`：等待独立并发 gate，执行子循环并处理 deadline；输出 completed/failed/exhausted 等结果。当前 deadline 包含等待 gate 的时间。
4. 同文件 `:374`，`_announce_result`：输入子任务终态与结果，包裹为不可信内容后构造 SUBAGENT Turn，下一步 scheduler.submit 到原 conversation；输出提交结果，不保证用户已收到。
5. `rincode/tui_rpc/spine.py:93`，`TuiTurnRunner.run` 的 SUBAGENT 分支：输入重新调度的结果 Turn，通过主循环处理并产生交付事件。

设计分析：独立历史减少主上下文负担，限流/超时限制资源扩散，统一重注入保持会话归属；代价是委派、结果整理和状态管理开销。不是每个任务都值得分给子 Agent。子工具集不注册 message/spawn，不能假设任意递归委派。

版本提醒：`spawn.py` 旧说明称没有墙钟时限，与当前 manager 的 timeout 实现不一致；按实现讲解。当前子任务持久状态属于工作树能力，不能宣称跨崩溃自动续跑或外部副作用 exactly-once。

选读验证：`tests/test_subagent_manager.py` 中 `test_cancel_by_session_cancels_queued_and_running_tasks`、`test_announce_result_routes_to_tui_session_key`。

暂缓：重注入如何排队交第 06 课；用户收到终态与取消竞态交第 07 课。

### 03.1 拆任务同时解决等待与上下文负担，也引入协调成本

教学场景：修复登录失败时，需要读认证逻辑、查已有测试、核对接口约定。主 Agent 可以把边界清楚的调查交给子 Agent，自己继续其他工作。这是任务分解示例，不代表实现会自动识别出这些子任务。

在当前代码中，是否委派由模型通过 spawn 请求表达。子 Agent 有自己的 messages，初始内容只有子系统提示与传入的任务文本，不自动继承主 Agent 的完整对话。这样中间搜索结果不必全挤入主上下文；代价是派发任务必须讲清目标、范围、约束与需要返回的证据。仅写“接着做刚才的事”可能缺失必要信息。

设计分析：适合独立调查或边界清晰的工作，是否减少总耗时取决于并行收益能否覆盖额外模型调用、重复探索和结果整理；不能假设 Agent 数越多越快。

### 03.2 spawn 只返回启动回执，实际子循环在后台运行

`SpawnTool.execute` 从当前调用上下文取 origin，调用 `SubagentManager.spawn`。Manager 检查会话限流，生成 task_id，保存任务记录，再 create_task 启动后台 `_run_subagent`，立即返回 started 回执。

主循环等待的是“委派请求完成”，不必等待子任务全部执行结束。随后主 Agent 可以继续迭代；也可能先结束本轮，之后再由子任务结果触发新的主 Turn。不能把所有动作画成一个主函数一直 await 到最终汇总的同步调用栈。

后台子任务获得 gate 名额后创建 executor，在自己的消息历史与工具集上进行模型—工具循环。共享 Provider、工作区路径不等于共享 messages，也不等于每项任务获得了独立 Git worktree。

### 03.3 四种限制针对四种不同的资源问题

| 限制 | 当前落点 | 解决的问题 |
| --- | --- | --- |
| 同时运行数量 | `_run_subagent` 中的 Semaphore | 太多子任务同时占用模型/执行资源 |
| 每会话一小时启动数量 | `spawn` 的滚动时间窗口 | 任务很快失败又不断重建，即使同时运行不多也可能持续消耗 |
| 迭代次数 | `_run_subagent_inner` 的循环上限 | 模型一直调用工具、不产出最终回复 |
| 墙钟时限 | 外层 `asyncio.timeout` | 排队或单次慢调用拖得太久；当前等待 gate 也计入期限 |

当前子工具集不注册 message 和 spawn，并继承禁用工具集合。设计分析：减少直接输出出口和递归委派带来的协调与资源问题；不据此宣称抵御任意恶意 Shell 行为。

### 03.4 结果按来源重新进入主会话，执行状态与交付状态分开

子循环返回 outcome 后，Manager 先保存 status/result，再调用 `_announce_result`。它把子任务输出包裹为不可信数据，创建 `TurnRequest(origin=SUBAGENT, conversation=原 session_key)` 并提交 Scheduler；主运行时再处理这个 Turn、形成面向用户的结果。

这条回传复用会话调度和出口，避免另建一条随意写聊天记录的旁路。子结果可能含文件或网页里的内容，包裹为数据有助于区分来源，但不等于证明摘要正确或消除了所有提示注入风险。

三个时间点分别是：started 说明已创建后台任务；子循环终态说明本次子执行结束；delivery_status=submitted 说明已把结果提交给 Spine。submitted 不表示用户已经收到，更不表示代码修复通过独立验收。

### 03.5 用调用上下文保存归属，避免并发会话串线

SpawnTool 是共享对象。如果使用一个可被所有 Task 改写的 `current_session` 字段，会话 A 先设置后暂停，会话 B 覆盖，再由 A 读取时可能取到 B。

当前用 `ContextVar[_SpawnOrigin]` 保留每个 asyncio Task 的调用上下文；origin 对象 frozen，set_context 创建新对象绑定。spawn 读取后再保存本任务的来源快照，结果回传不靠完成时的某个全局“当前会话”。这解决路由归属，不提供跨子任务的文件锁。

### 03.6 完整流程与边界

以“调查认证测试并返回缺失场景”为例：主模型生成完整子任务说明 → spawn 登记并返回 task_id → 子任务排队、读测试、形成结果 → Manager 保存 outcome → 用原 session_key 重注入 → 主 Agent 结合结果继续处理或交付。

若启动频率达到上限，spawn 直接返回失败；运行超时或异常走失败结果回传；迭代耗尽标记 exhausted；外部取消时记录 cancelled 并继续传播取消信号，不假定仍走普通结果公告。结果提交异常单独记录 delivery_status=failed；后台 Task 结束后 done callback 清除内存运行索引。

当前文件工具仍以相同 workspace 构建；单批写串行不能阻止两个子 Agent 修改同一文件。若希望进一步降低冲突，需要任务所有权划分、工作区隔离或合并策略，这些不能冒充当前实现已经提供的完整保证。

可选复述：用自己的话解释“为什么有并发数量限制，还要限制每小时启动数量”，以及“为什么子 Agent 已结束不等于用户已收到”。本节不强制等待作答。

本次验证：重新阅读 SpawnTool 与 SubagentManager 的当前实现，仅展开本课并记录进度，未修改实现或运行付费调用。

### 03.7 追问：多个 Agent 修改同一文件如何处理

用户追问：“所以这个文件冲突咋整”。以下区分当前代码与可选设计；本次没有实现协调机制。

当前子任务共享 workspace。`WriteFileTool.execute` 直接覆盖内容，没有基于读取时版本的检查；`EditFileTool.execute` 会重新读取文件并匹配 old_text，可以发现部分过期片段，但不是完整的版本控制。子任务的 BoxLite executor 同样把该 workspace 作为可写卷挂载，因此独立执行器不意味着独立文件副本。

先看丢失更新：A、B 都基于 v0 推理；A 写入 v1；B 随后把基于 v0 生成的完整文件写回，A 的修改被覆盖。两次写可以完全不重叠。只在写操作上加互斥锁并不能识别旧内容；覆盖式原子写也不能解决此问题。

可选方案按复杂度区分：

1. **并行调查，主 Agent 统一应用修改。** 子 Agent 只返回发现、建议或候选补丁，主 Agent 对照最新内容按顺序应用并验证。适合先降低协调复杂度；代价是实际修改环节串行。只读需要在工具和执行器约束中落实，不能保留任意可写 Shell 后仅靠提示词约定。这是提议，不是当前默认行为。
2. **按文件划分修改责任。** 由协调方分配可写范围，共用配置和接口文件集中修改。易实施但跨模块任务仍可能碰撞；口头分工不是程序强制的权限边界。
3. **真正并行修改时，每项任务独立 worktree。** 从明确基线派生工作目录及分支，把文件工具与 Shell 工作目录都绑定到对应 worktree；任务完成后向同一集成分支逐个合入，每次以最新集成状态解决冲突并测试。隔离避免执行期间直接覆盖，但不会自动消除合并时的文本冲突或跨文件语义冲突。还需要工作区清理与依赖环境管理。Git worktree 的基本行为见 [官方文档](https://git-scm.com/docs/git-worktree)。

若必须在共享目录并发写，可采用乐观并发控制：读取时保存文件摘要，提交修改时在同一个受协调的临界区内重新读取、比较摘要、执行写入；变化则拒绝旧修改，要求重新读取并调整。所有写入路径需遵守同一协调机制，不能检查完后释放锁再写，也不能只保护文件工具而忽略 Shell。该方式检测冲突，不自动理解或合并业务语义。

教学取舍：针对当前共享目录实现，优先讨论“并行调查、写入集中”；确有并行开发需求时再引入工作区隔离和集成验收，不为只读调查任务一开始就添加整套分支合并系统。不同文件改动也可能破坏同一个接口，因此最终仍需组合后的测试。

## 04 对话越来越长怎样保留有用事实

状态：**已展开，快速带读**（2026-09-27）。可选自查：为什么已经持久化历史，仍需要上下文管理？为什么不能随意删除一半 tool 消息？

主链：新 Turn → 读取 Session → 按预算组装 segments 和历史 → fast/slow/fallback 选择 → 校验工具消息结构 → 发给模型 → 本轮清理后的事实保存到 Session。

必读顺序：

1. `rincode/session/manager.py:496`，`SessionManager.get_or_create`；`rincode/agent/loop/main.py:602`，`_context_messages_for_session`：输入会话标识，得到持久记录的工作视图，下一步交组装器。
2. `rincode/agent/loop/main.py:657`，`_assemble_context_messages` → `rincode/context_engine/assembler.py:74`，`ContextAssembler.assemble`：输入历史、当前消息和预算，调用各 segment builder，输出本轮请求窗口和组装元数据。
3. `rincode/context_engine/factory.py:63`，`build_context_engine`：装配支线，核对 Identity/Bootstrap/Memory/Skills/Curator 的真实绑定。当前只有一个 ContextAssembler，旧 engine 字段不再分派成三个引擎。
4. `rincode/context_engine/segments/curator.py:104`，`CuratorSegmentBuilder.build` → `rincode/context_engine/curator.py:414`，`CuratorAssembler.build`：输入候选历史，走 fast/slow/fallback 分支；输出选择的历史和工作状态。归档引用在当前实现中会参与恢复和保护，不能沿用旧文档中“只有引用不注入”的结论。
5. `rincode/context_engine/history_trimmer.py:65`，`HistoryTrimmer.canonical_ids`、`trim`：输入候选消息与预算，补齐调用/结果关系并裁剪，输出历史及可用性状态；本轮完成后回到 `_save_turn` → `SessionManager.save` 保存新事实。

设计分析：持久记录用于追溯，请求窗口用于有限预算内推理；摘要/筛选节省输入也可能丢细节。原始记录、受保护消息和 fallback 降低风险，但不能证明模型永远记得关键约束。Memory 插件内部实现停在接口边界。

选读验证：`tests/test_session_manager.py`；`tests/test_history_trimmer.py` 的 `test_trim_never_orphans_tool_results`；`tests/test_curator_archive_refs.py` 的 `test_archive_ref_is_protected_and_makes_oversized_context_retryable`。这些是代码规则的检查，不是模型记忆准确率成绩。

暂缓：最终物理请求超窗保护及缓存交第 05 课；上下文质量评测交第 08 课。

### 04.1 痛点是有限输入空间与跨轮约束同时存在

教学场景：用户开头要求“修复登录问题，但不能改接口”，后面产生大量搜索结果、文件内容和测试日志。全部历史反复发送，会增加请求输入并可能超过窗口；简单保留最后 N 条，则可能丢掉开头的限制。上下文工程需要选择本轮真正要看的材料，同时维护消息协议结构。

这里区分两份数据：Session 保存已持久化的会话记录，ContextAssembler 从记录中构建本次模型请求的视图。窗口里少发某段历史，不等于删除 Session 的对应记录。也不能把 Session 说成所有原始工具字节的无损仓库：`_save_turn` 保存前会清理临时消息并截断超长工具正文。

### 04.2 先组装其他片段，再决定历史能占多少

`AgentLoop._assemble_context_messages` 把候选历史、当前消息和预算交给 `ContextAssembler.assemble`。组装器先并行构建彼此独立的 Identity、Bootstrap、Memory、Skills 等片段，再得到实际系统前缀、当前用户消息和工具定义；之后让依赖这些固定开销的 Curator 选择历史。

最终消息形状是 `[system, *selected_history, current_user]`，工具定义作为模型调用的另一个参数。Memory 后端是否存在、Skills 是否命中，会影响实际片段内容，不能假设每轮都有同样大小的前缀。

设计分析：先确定实际开销，再选择历史，比按消息条数预留更贴近请求大小；并行构建只用于彼此独立的片段，历史选择必须等待前缀完成。这里的最终请求预算复检在第 05 课继续展开。

### 04.3 快路径、慢路径与降级各有职责

| 路径 | 触发 | 具体做法与取舍 |
| --- | --- | --- |
| fast | 估算历史 Token 低于可用历史预算乘阈值 | 历史转为可发送形状，无需额外 Curator 模型整理；最终仍过预算守卫 |
| slow | 历史较长 | 有界 Curator 模型循环提出 ContextPlan，选择消息、归档引用和工作状态摘要；需要额外调用且可能选错 |
| fallback | 整理超时、异常或未得到可用计划 | 用规则选择 protected、相关性较高与近期消息，继续检查结构和预算；可用性更可预测，但不保证语义最优 |

Curator 不是每次把全部内容压成一段总结。它生成的是有结构的计划，包括应保留的消息 ID、归档引用及可选 working state；本地代码验证并组装。慢路径只持有整理工具，不是再次执行用户的 Shell 或修改任务。

不合格计划可以在步骤上限内修正；最终不能构造有效请求时，不能把仍超限的状态伪装成通过。fallback 也不能越过预算和协议检查。

### 04.4 工具调用和结果必须作为关联结构处理

例如：

```text
assistant: tool_calls=[{id: call_7, name: read_file, ...}]
tool:      tool_call_id=call_7, content=文件内容
```

只保留后一条，会出现找不到父调用的结果；只保留前一条，会出现未收到结果的调用。`HistoryTrimmer.canonical_ids` 根据调用 ID 补齐依赖，保持原顺序和有效用户起点；一个 assistant 发起多个工具时，补齐可能涉及整组调用与结果，不是机械地只保留相邻两条。

超预算时 `trim` 按用户轮次分组，优先移除未受保护、优先级较低的组，每次删除后重新补齐结构并估算。当前慢路径验证还用 `structural_errors` 检查缺父调用或缺结果，不能仅因 Token 数足够小就接受。

设计分析：在信息取舍之外维护协议结构，避免一份语义上看似有用、格式上却无法作为合法工具历史的输入。代价是保留一个结果可能必须连带更多消息，压缩不能任意精确到目标长度。

### 04.5 归档和保护降低信息丢失风险，但不是语义保证

当前 `_archive_message_ids` 会把显式选中的当前会话归档引用映射回保存记录，补最近用户锚点及工具结构，并在这一裁剪过程保护这些消息；不能将“记录了归档路径”直接等同于“模型已经看见原内容”。

普通 protected 标记来自开头消息的位置规则，相关性也带启发式。保护已选消息不等于自动识别用户每一条重要约束；摘要和选择计划也可能出错。因此“输入没有超限”“工具消息没有拆断”“不能改接口的约束被保留”需要分别验证，前两项不能证明第三项。

### 04.6 把一次长会话重新串起来

新请求到来 → 读取 Session 保存记录 → 构建系统/Skills 等片段和当前用户消息 → 根据历史规模走 fast 或 slow → 失败时规则 fallback → 保留有效工具关联、裁剪低优先级历史 → 最终请求预算守卫 → 主模型继续执行 → 本轮清理后的新增消息持久化。

在“不能改接口”的示例中，预期是保留仍有效的约束和当前错误相关证据，减少已经无用的日志；这是设计目标，是否做到了需要以实际组装消息与任务结果检查。接下来第 05 课解释完整预算与缓存：少发送历史与复用服务端前缀是不同机制。

可选复述：说明为何短历史不必额外调用模型整理；再举一例解释工具结果不能单独保留。本节不强制停下来作答。

本次验证：重新阅读组装器、Curator fast/slow/fallback、归档引用和 HistoryTrimmer 实现；仅展开课程，未改源码或新增模型调用。

## 05 怎样控制请求大小并复用稳定前缀

状态：**已展开，快速带读**。已覆盖压缩与预算、Curator 相关性及关键词追问，并继续讲缓存的设计与边界。

主链：组装消息 → 策略处理及工具定义 → 完整请求预算检查 → 缓存能力判断/请求准备 → Provider → usage 回执 → 物理调用记录。

必读顺序：

1. `rincode/agent/loop/main.py:1042`，`_prepare_model_request`：输入当前 messages/tools/model，下一步调用请求预算函数，输出可发送的请求或超预算失败。
2. `rincode/agent/request_budget.py:53`，`prepare_request_budget`：核算消息、工具和输出预留，保护必要消息及工具配对，再收缩可移除内容；无法容纳时明确失败。请求副本不能随意改写持久历史。
3. `rincode/call_efficiency/provider.py:96`，`CallEfficiencyProvider.chat_with_retry`，及 `chat_stream`：模型调用适配边界；准备请求和记录每次物理调用，重试/fallback 必须按实际请求处理。
4. `rincode/call_efficiency/runtime.py:94`，`CallEfficiency.prepare` → `rincode/call_efficiency/cache.py:106`，`apply_anthropic_cache_plan`：根据实际能力处理显式缓存标记；不把某供应商策略强加给所有供应商。
5. `rincode/call_efficiency/runtime.py:135`，`CallEfficiency.record`：输入实际模型与 usage，输出用量/费用记录；缺失回执不能冒充零消耗。

设计分析：尽量稳定系统提示和工具前缀有利于服务端前缀复用；缓存是否命中由服务端和请求决定，不是本地把回答存进字典。缓存不扩大模型上下文窗口，也不保证每次请求命中。为缓存稳定性删掉当前必要约束会损害任务质量。

版本提醒：当前运行时入口使用 CallEfficiencyProvider；仓库中的旧 CacheOptimizer/TokenWise 代码不能直接当成默认主链。历史稳定前缀对照实验的负对照是人为扰动前缀，不能讲成产品优化前后。

选读验证：`tests/test_request_budget.py` 的 `test_budget_counts_tools_and_output_reserve_without_losing_latest_user`；`tests/test_call_efficiency.py` 的 `test_optimize_mode_strips_external_markers_for_automatic_cache_provider`。注意 off/observe 不改请求，optimize 才应用缓存计划，命中仍需由供应商回执确认。

暂缓：账本如何参与任务级成功率/成本聚合交第 09 课。

### 05.1 整理本身包含压缩，请求发送前还有独立的预算保护

用户此前问到的默认阈值是 `int(available_history * 0.60)`；历史估算 Token 小于阈值走 fast，否则尝试 slow。这里按保存历史建立的 manifest 求和，不按上轮缩小后的模型窗口计数。

当前机制包含三个不同动作：Curator 选择本轮保留哪些原消息；可通过 working state 将目标、未完成事项和决策整理成简短状态；预算不足时由本地代码缩短工具输出、删除可移除的历史块。前两项属于语义选择/摘要能力，后一项是有损截断和删除，不应该都称为无损压缩。

当前统一 ContextAssembler 拥有 compaction，因此主循环前后的旧 `MemoryConsolidator.maybe_consolidate_by_tokens` 分支被跳过。不要因为仓库里还存在 MemoryConsolidator 类，就讲成每轮 Curator 后必然再执行一套旧摘要压缩。

### 05.2 Curator 自己不一次吞下无限历史正文

`rincode/context_engine/curator.py:921` 的 `_curator_input_payload` 提供最近 12 条 manifest、按持久化 relevance 优先级排序的前 40 个候选及 working state；每条 manifest 的 snippet/summary 是限长文本前缀，不是调用模型生成的语义摘要。这条候选排序没有计算当前问题与历史的 embedding 相似度。当前用户输入在 Curator 的决策载荷中也被截为最多约 1200 字符，主请求本身仍保留当前用户消息。

Curator 可用内部历史搜索、归档检索等工具继续查看信息。12 与 40 两组可能重叠，不是固定 52 条独立原消息。候选有界减少输入膨胀，但也可能漏掉低排序的重要材料，仍需检索或质量评测。

`write_working_state` 限制 goals 最多 8 项、open_threads 最多 12 项、decisions 最多 20 项，每项限长约 400 字符。它是受控摘要状态，不是保证容纳任意多未完成事项的无限记忆。

在 `_slow_path` 中，每次 Curator 模型请求也经过 `prepare_request_budget`，按整理模型窗口预留 2048 输出 Token；超限返回 fallback 原因。默认整理最多 12 步，受配置默认 30 秒总超时约束，失败后走规则降级，不会无限调用另一位整理器。

### 05.3 主请求变大时，按明确顺序缩短或拒绝

`rincode/agent/request_budget.py:53` 的 `prepare_request_budget` 接收最终 messages、tools 和输出预留，操作副本并记录预算证据：

```text
核对消息结构与估算总输入
  → 若超限，缩短允许裁剪的工具正文并加截断标记
  → 仍超限，删除可移除的完整历史块，保持工具调用/结果关联
  → 重新校验和估算
  → 能容纳则发送；必需输入仍超限则抛 RequestBudgetExceeded
```

所有 system/developer、最新 user 和调用方显式指定的必需消息受到保护；工具 Schema 也计入预算。这里的“旧工具输出”实现会遍历非必需的 tool 消息，并不是简单硬编码只删三条以前的结果。

每次主模型调用前都检查，是因为同一 Turn 内也会不断追加工具结果，不能只在 Turn 开头整理一次。`_prepare_model_request` 还按实际目标模型窗口检查，重试或 fallback 的请求通过 request_transform 复检。

此外，若 Provider 明确返回需压缩的上下文错误，主循环还有 `_emergency_shrink`：保留最近三条工具结果正文，将更旧正文替换为占位符，最多两次有实际删减的紧急重试。这是错误后的单独恢复分支，不是所有正常请求必经步骤。

### 05.4 历史增长仍有上限，预算合法不代表保住了所有事实

对“后面整理也整理不动”的回答应拆开：

- 整理器的模型输入有候选数量、文本长度、请求预算、步数和时间上限；整理失败有规则降级。
- 本地仍需处理完整候选 manifest。按当前代码推断，在预算配置基本不变、保存历史持续高于阈值时，后续 Turn 可能反复走慢路径；上轮窗口缩短不会自动缩短 Session 的历史计数，长会话仍有扫描和整理开销。
- 本地裁剪可以减少请求大小，但会丢细节；摘要也有语义损失，不能保证任意长任务始终保持相同质量。
- 如果 system、当前用户消息、必要证据和工具定义等不可移除部分已经放不下，代码拒绝本次模型请求，而不是悄悄删除用户要求或无限压缩。

以“必须保留接口约束，但旧测试日志很长”为例：优先保留约束和当前失败证据；日志可被选出窗口或缩短，决策可形成 working state。若整理失败，用规则形成较保守输入；若必要输入仍太大，则明确超限。任务拆分、按需检索或更大窗口属于进一步应对方式，不等于当前实现已能无限续聊。

可选自查：解释“保存历史长度”“Curator 首次输入长度”“主模型本次输入长度”为什么不是同一个量。缓存部分见 05.6–05.8，不重复基础整理流程。

本次验证：读取当前整理载荷、工作状态限长、请求预算及错误后收缩实现，并核对相关测试源码；未修改运行时代码或调用模型。对应行为测试包括 `test_required_system_latest_user_and_tool_schema_are_rejected_when_too_large` 与 `test_dropping_old_tool_exchange_keeps_call_and_results_paired`。

### 05.5 追问：相关性、目录和摘要具体如何产生

用户问：“相关性排序是咋做的，embeding直接算相似度？目录和摘要是啥形式，啥时候生成的”。本节纠正术语可能引发的误解：manifest 中叫 summary 的字段只是较长的前缀摘录；Curator 可更新的 working state 才包含模型提炼的目标、决策等内容，二者不要混为一谈。

每次 `CuratorSegmentBuilder.build` 组装本轮上下文时，先调用 `CuratorArchiveStore.build_manifest`，这一动作发生在 fast/slow 判断之前。它遍历 Session 保存消息，读取旧 manifest 的分数与归档标记，生成新目录并写入该会话对应的 JSON 文件。不是每次工具返回立即调用模型生成摘要，也不是主循环每次模型调用都重建目录。

每条 `ManifestItem` 保存 id、role、timestamp、估算 tokens、turn_id、工具 group_id、snippet、summary、keywords、relevance、protected、archived、archive_ref。id 来自会话消息下标。`snippet=_snippet(content, 240)`，`summary=_snippet(content, 420)`；`_snippet` 先合并空白，再截取开头并加省略号，长度单位是字符而非 Token，不具备识别重点的能力。

候选 relevance 的来源与规则：

- 有旧目录分数则沿用，没有则从 0.5 开始。
- 最近 12 条消息至少设为 0.75。
- `idx < protect_first_n * 2` 的开头消息至少设为 0.8；默认 protect_first_n=3 对应前 6 条消息，不能精确称为 3 个完整对话轮次。
- 归档动作把相应分数降到至多 0.45；之后重新建目录时仍会应用上述位置规则。
- Curator 模型可调用 `curator_set_relevance` 指定分数，由程序限制在 0–1 并保存；这不是每轮对全部消息强制执行的语义评分。
- 首次交给 Curator 的候选按 `(relevance, id)` 降序取前 40 条，同分优先较新的消息。此步骤不依据当前 query 重新计算语义相似度。

当模型主动调用 `curator_search_history(query)` 时另有搜索评分：`关键词交集数量 + item.relevance + 最近12条加0.25`。有查询关键词但零交集的项跳过，结果再按分数和消息 id 降序。关键词由正则提取英文/数字/下划线/连字符的长度至少 3 的片段，去少量停用词、去重，最多 16 个；不是 embedding，也没有中文分词。纯中文 query 可能取不到关键词，此时跳过关键词过滤、主要按已有优先级与近期加分排序。

当前源码中 `relevance_decay` 与 `relevance_reference_boost` 只发现配置声明，未见消费位置。因此不能声称已经实现逐轮 0.95 衰减或被引用自动加分；以前因近期规则提高的分数可能随旧目录保留。这是当前启发式实现的边界，未在本次教学中改动。

设计分析：目录构建无需 embedding 或摘要模型调用，成本与依赖较少；后续由 Curator 模型结合任务进一步选择，但初始候选和搜索的召回能力受到位置规则、词面匹配及截断限制，特别是跨措辞或中文查询。不能把它表述成向量语义检索系统。

源码证据：`rincode/context_engine/curator.py:197` 的 `build_manifest`；`:331` 的 `set_relevance`；`:637` 的历史搜索执行；`:895` 的 `_snippet`；`:902` 的 `_keywords`；`:921` 的初始载荷；`rincode/context_engine/segments/curator.py:112` 的生成时机。本次仅补充课程事实，没有改动评分实现。

### 05.6 重复输入的痛点与稳定前缀

教学场景：一次修复任务反复执行读文件、修改、测试，每次模型调用都携带项目规则、工具定义及先前消息。即使请求没有超过窗口，这些重复输入仍可能带来重复处理成本。Prompt Cache 的目标是复用服务端已处理的相同输入前缀；新的工具结果和回答仍需处理，不能把它理解为本地缓存上一份答案。

以抽象请求布局示意：稳定规则与工具定义 P，已有对话 H，新工具结果 R。连续调用从 P+H 变成 P+H+R，服务端在满足自身缓存条件时可以复用此前的前缀。示例不承诺缓存命中，也不表示各 Provider 的实际协议布局相同。以 Anthropic 的显式缓存为例，前缀包含 tools、system、messages；机制说明参见 [官方 Prompt Caching 文档](https://platform.claude.com/docs/en/build-with-claude/prompt-caching)。

`ContextAssembler._build_user` 将当前时间、channel、chat 放到当前用户消息中，而不是系统开头；保存会话时剥离该运行时前缀。设计分析：这有助于避免每轮变化的时间过早破坏公共前缀。但 system 还可能包含变化的 Memory、Skills 或 Curator working state，因此不能宣称当前系统提示永远稳定。Curator 改变历史选择也可能降低前缀复用，保留当前任务所需事实比单纯提高命中率优先。

预算与缓存分别回答两个问题：预算估算完整输入加输出预留能否放进窗口；缓存影响其中重复输入的处理成本。即使示例中 20k 输入有 18k 命中，预算仍需按完整 20k 输入计入，而非只按剩下 2k。缓存不能替代上下文整理，也不能解决必需输入已经超窗的问题。

### 05.7 按 Provider 能力准备请求，统一管理缓存标记

实际装配在 `rincode/cli/_runtime_assembly.py:138`：创建 CallEfficiency，再用 CallEfficiencyProvider 包装真实 Provider。主循环经请求预算检查后调用该包装器；普通调用、流式调用以及重试调用在各自实际尝试边界准备缓存策略并记录回执。

`CallEfficiency.prepare` 首先判断 mode：off 与 observe 均不改请求；observe 记录调用，off 不追加调用账本。这里的 off 不表示能关闭供应商自己的自动缓存。`CallEfficiencyConfig.mode` 默认是 observe，遗留 cache_optimization=True 字段不能据此推断请求默认启用了优化。

只有 optimize 才进入当前代码的能力分支：

- provider_automatic：不添加 Anthropic 风格标记，移除这层识别到的不适用外部标记。当前注册表将 OpenAI、DeepSeek 等映射到这一类；这是本地实现分类，不是对所有供应商最新接口能力的完整描述。
- anthropic_explicit：若已有合法且数量合规的标记，保留外部计划；否则清理并重新生成计划。当前实现采用显式标记方案，不能说成 Anthropic 只支持这一种方式。
- none：不生成缓存计划，并清理该层识别到的不适用标记。

自动生成显式计划时，默认最多 4 个标记：先标最后一个工具定义，再标最后一条 system 的末尾，剩余额度用于最后几条非 system 消息的末尾。标记值为 `{"type": "ephemeral"}`。它表示请求中的缓存边界，不是让 Python 自己保存模型中间状态，也不代表每个被标记的位置均会命中。

设计分析：把计划集中到一层，可以避免上游与 Provider 重复添加标记，以及切换模型后继续沿用不兼容字段。代价是要维护能力判断；不应给全部供应商无差别注入相同字段。源码入口：`rincode/call_efficiency/provider.py:96`、`rincode/call_efficiency/runtime.py:94`、`rincode/call_efficiency/cache.py:106`。

### 05.8 从请求计划走到实际用量证据

请求返回后，`CallEfficiency.record` 归一化供应商 usage，记录缓存读取、写入、输出用量及模型等信息。每次实际重试/fallback 都应进入自己的调用记录，不能只记录最终成功那一次。缺少 usage 不能记成已确认的零消耗；加入 cache_control 也不能记成已经省钱。

完整例子：读文件结果回填 → 按当前目标模型检查完整请求预算 → observe 原样发送，或 optimize 按能力处理缓存标记 → Provider 返回新输出和用量 → 保存调用记录 → 主循环继续。若换了 fallback 模型，先对那次目标模型做请求转换，再准备其缓存策略；记录异常不会吞掉 Provider 错误，账本写入失败也不应让已经成功的模型调用变成失败任务。

可选复述：解释为何“20k 输入，18k 缓存命中”仍不能发进只有 10k 可用输入空间的窗口，并说明应该看什么证据判断缓存真正生效。本节不强制等待作答。

本次验证：重新阅读装配、请求预算、CallEfficiencyProvider、缓存计划及配置，并阅读 observe 不改请求、optimize 不重复添加标记的相关测试。仅更新课程文档，没有修改运行时代码，没有重跑测试或付费模型调用。缓存收益仍需实际回执和同口径对照验证。下一课进入会话顺序与前后台调度。

## 06 一个后台慢任务为什么不该拖住所有用户

状态：**已展开，快速带读**（2026-09-27）。可选自查：只加一个全局 semaphore 能同时保证会话顺序和前台响应吗？

主链：TurnRequest → Scheduler 按 conversation 路由 → Lane 排队 → 来源池名额 → runner → terminal。

必读顺序：

1. `rincode/spine/turn.py`，`TurnRequest`、`Origin`、`BusyPolicy`：输入来源和会话信息，形成不可变请求，下一步 submit。
2. `rincode/spine/scheduler.py:462`，`Scheduler.submit`：输入请求，创建/选择会话 Lane，输出 Handle；关闭中的调度器拒绝新提交。
3. 同文件 `:100`，`Lane.submit` → `_run_worker`：根据 APPEND/INJECT/INTERRUPT 安排请求或中途消息，worker 一次推进一个 Turn。
4. 同文件 `:60`，`OriginPools.for_origin` → `Lane._run_turn`：按 USER 与 CRON/SUBAGENT 来源使用不同池，进入 runner，输出终态。

设计分析：Lane 保护同一会话的顺序，两池保护不同来源的资源名额；代价是同会话可能被前序任务阻塞，空闲池名额不能互借。SUBAGENT pool 处理结果重注入，实际子任务另有 gate。池隔离不会抢占同 Lane 中的后台 Turn。

入口差异：底层 Scheduler 支持排队，当前 `turn_send` 会拒绝已忙会话；不能把底层能力直接描述为所有界面提供的功能。

选读验证：`tests/test_spine_scheduler_lane.py` 的 `test_lane_runs_fifo_one_at_a_time`；`tests/test_spine_scheduler_pools.py` 的 `test_user_pool_is_independent_of_a_full_system_pool`。

暂缓：取消后的资源归还交第 07 课；P95 的对照和口径交第 09 课。

### 06.1 会话顺序与跨会话资源是两个约束

教学场景：会话 A 正在修改登录逻辑，随后又收到要求补测试的请求；同时会话 B 有另一条用户任务，定时任务也在运行。如果 A 的两个 Turn 并发读取同一份旧会话状态并执行，后一个请求可能缺少前一个结果；如果整个系统只允许一个 Turn，B 又会无端等 A。

当前使用两层调度：Lane 按 conversation 串行推进，OriginPools 按来源限制跨 Lane 运行数量。Lane 是内存队列加 asyncio worker，不是单独线程。每个 Lane 同时至多运行一个 Turn；不同 Lane 能否同时运行还取决于来源池名额。

设计分析：Lane 保护经过这个调度器的会话执行顺序；它不是文件锁，也不隔离不同会话或子 Agent 的共享工作区。来源池控制运行资源，但单个全局 semaphore 无法单独保证会话顺序；若所有任务共用同一池，后台任务占满名额后用户也只能等待。

### 06.2 请求从提交到执行的具体路线

`Scheduler.submit` 读取冻结的 TurnRequest，先计算有效 busy 策略，再按显式 conversation 选择 Lane；没有显式值时用 channel:chat_id。新会话按需创建 Lane，返回 TurnHandle 供等待或取消。

默认 APPEND 进入 Lane 的 deque 尾部。`_run_worker` 每次 popleft 一个请求，创建并等待对应 `_run_turn`；这一项结束并完成收尾后，才处理下一项。因此 A1、A2 同在一个 Lane 时不能同时运行，即便来源池还有很多空闲名额。

`_run_turn` 先等待 `OriginPools.for_origin(req.origin)` 返回的 semaphore，获得名额后发送 TurnStarted 并调用 runner。TUI 的实际绑定为 `TuiTurnRunner.run` → `AgentLoop.run_turn`，继续已有的模型—工具循环。名额覆盖 runner 的整轮执行，包括工具等待；不能把这个池直接称作每次 HTTP 模型请求的独立限流器。

runner 返回后离开 semaphore 上下文，后续发送终态并由 worker 解析主 Future。接受请求、获得运行名额和执行完成是不同时间点。取消与收尾的所有权在下一课展开。

### 06.3 前后台各自保留名额，以及这项隔离的边界

`OriginPools` 创建两个独立 Semaphore：USER 进入 user 池，CRON 与 SUBAGENT 进入 system 池。这里 SUBAGENT 是子结果回到主会话后产生的处理 Turn，实际子 Agent 循环仍在 Scheduler 外受另一道 gate 控制。

例如配置 user=2、system=1（教学示意，不冒充运行配置）：其他 Lane 的一个后台任务已占 system 名额时，只要目标用户 Lane 可推进、user 有空位，用户任务就能运行。两个池没有额外共同总上限，名额也不互借，因此这个 Scheduler 内取得运行名额的 Turn 总数至多为两池容量之和；不能外推为整个进程所有子 Agent 或 API 请求的总并发。

设计取舍：保留 user 名额减少后台对前台的名额挤占，但 user 空闲时，system 也不能借用这部分容量。两池仍可能共享 CPU、网络及上游限额，不保证所有前台请求零等待。

更直接的边界是同一 Lane：如果它正在执行后台 Turn，APPEND 的用户请求仍在其后等待；即使 user 池空闲也不会自动越过队首或抢占。来源池隔离解决跨 Lane 的名额竞争，Lane 顺序仍然生效。

### 06.4 会话忙时，三种意图要由程序明确表达

| BusyPolicy | 当前行为 | 使用含义示例 |
| --- | --- | --- |
| APPEND | 请求排到队尾，等待独立运行 | 做完当前任务，再做这件事 |
| INJECT | 放入 mailbox，在下一次主循环模型调用前 drain 并追加 user 消息；若结束前没被消费，回退 APPEND | 给当前任务补充要求 |
| INTERRUPT | 对当前 payload 调用 cancel，把新请求放队首；旧 Turn 收尾后才开始新 Turn | 停下当前任务，先处理新的请求 |

`drain` 由 Lane `_run_turn` 创建，经 runner 传给主循环；`AgentLoop._run_agent_loop` 在每次迭代的模型请求前读取。INJECT 不是把字直接塞进已经发出去的模型请求，也不启动同会话的第二个并行循环。已合并 inject 的 Future 跟随当前 Turn 的 outcome；未合并则成为后续独立 Turn。

`Scheduler._effective_busy` 仅允许 USER 使用 INJECT/INTERRUPT。CRON 或 SUBAGENT 请求这两种策略时降级 APPEND，并记录日志。设计分析：避免后台结果打断用户工作，控制资格来自请求来源而非正文自称“紧急”。

底层支持这些策略，不意味着所有产品入口已提供。当前 TUI `turn_send` 发现同会话有 pending/running 工作就抛 TurnInProgressError，且它构造的 TurnRequest 使用默认 APPEND。对这一路普通发送，不能描述成用户忙时发送就自动注入或排队；还要看入口是否允许提交相应策略。

### 06.5 用一个场景收尾

以可提交 APPEND 请求的底层入口为例：A1、A2 进入同一个 Lane，A1 先取得 user 名额并运行，A2 等待；B1 在另一 Lane 且有剩余 user 名额时可以与 A1 并行；后台 C1 使用 system 名额。A1 的模型—工具循环结束、终态收尾后，A2 才继续。如果同 Lane 的用户明确提交 INTERRUPT，运行中任务先收到取消信号，新请求等待收尾后接管，不能假设取消会回滚已经完成的文件修改。

可选复述：用自己的话说明为何“来源池已经分开”仍不保证同会话的用户请求立即执行。本节不强制等待回答。下一课沿这个场景解释取消信号、名额归还、Future 完成和界面状态清理为何要分开。

源码证据：`rincode/spine/scheduler.py:60` 的 OriginPools、`:100` 的 Lane.submit、`:236` 的 worker、`:332` 的执行、`:462` 的 Scheduler.submit 和 `_effective_busy`；`rincode/agent/loop/main.py:1340` 的 drain；`rincode/tui_rpc/methods/turn.py:144` 的入口拒绝。这里只更新课程，没有修改调度实现。

本次验证：通过 `.venv/bin/python -m pytest -q` 运行 7 个现有用例：`test_lane_runs_fifo_one_at_a_time`、`test_user_pool_is_independent_of_a_full_system_pool`、`test_no_cross_pool_borrow`、`test_non_user_interrupt_does_not_preempt_the_running_turn`、`test_user_interrupt_preempts_then_runs_before_appended_backlog`、`test_inject_merges_into_host_and_chains_its_outcome`、`test_undrained_inject_falls_back_to_append_with_a_log`。结果为 **7 passed in 0.57s**；验证这些局部调度规则，不是生产延迟测试或用户掌握度验收。

## 07 点击停止后什么才算真正结束

状态：**已展开，快速带读**（2026-09-28）。可选自查：为什么“把 Task.cancel 调一下”和“清理完成”不是同一个事件？旧请求为什么可能影响新请求？

主链：turn_cancel → Lane.cancel_turn → payload CancelledError → 离开池上下文释放名额 → 终态通知与关联清理 → worker 解析 Future/清运行字段。

必读顺序：

1. `rincode/tui_rpc/methods/turn.py:312`，`turn_cancel`：输入会话/当前句柄，取消目标及本会话子任务，进入底层取消传播。
2. `rincode/spine/scheduler.py:140`，`Lane.cancel_turn`；`rincode/agent/loop/main.py:2170`，`AgentLoop.run_turn` 的取消分支：取消在层间传播，子任务跟随取消，不能吞成普通成功。
3. `rincode/spine/scheduler.py:332`，`Lane._run_turn` → `_emit_terminal`：离开 semaphore 后尝试终态；终态 sink 有有限等待和重复取消保护。
4. `rincode/tui_rpc/spine.py:315`，`_make_tui_sink` 中 `_finish` / `_drop`：等待已排队流事件，按 request identity 清关联与活动记录，发送完成/错误事件。
5. `rincode/spine/scheduler.py:236`，`Lane._run_worker` 的 finally；`TurnHandle.result`：worker 拥有主 Future 的解析权；调用方取消等待不会自动取消共享工作。输出确定的句柄结果和可继续的 Lane。

设计分析：明确每份状态的清理者，避免重复终态、悬挂 Future、旧清理误删新关联；代价是不能用一个“已结束”布尔值代表所有阶段。池名额释放、Lane 可推进、前端槽位清除发生在不同位置。sink 尝试发出终态也不等于外部用户确认收到。

选读验证：`tests/test_spine_scheduler_lane.py` 的 `test_repeated_cancel_during_terminal_failure_cleanup_is_idempotent` 与 `test_terminal_sink_that_swallows_cancel_cannot_hold_lane_past_deadline`。

暂缓：退出整个 Runtime 的完整资源关闭可在本课选读 `Scheduler.shutdown` 与 `RuntimeAssembly.close`，不扩展为分布式 exactly-once 保证。

### 07.1 停止信号与完成清理之间有一段过程

教学场景：用户在一次模型—工具循环中点击停止，随后立刻提交新任务。如果只把界面改成已停止、实际旧任务仍在执行，就可能继续产生输出、保留运行名额，或者触发新请求的 TurnInProgressError。

本课区分三件事：请求取消、协程退出并释放它管理的资源、用户界面收到相应事件。`Task.cancel()` 请求在协程执行中传播 CancelledError，不是同步强杀；外部 API、子进程及已经发生的文件写入也不因此自动回滚。以下只沿本项目已实现的调度和子任务清理路径讲，不把它外推成所有远端工作均已停止。

### 07.2 取消发给执行任务，结果仍由 Worker 完成

TUI 的 `turn_cancel` 从 active-turn 表取到句柄，调用 `TurnHandle.cancel` → `Lane.cancel_turn`。若请求还在 pending 队列或未合并的 inject mailbox，移除它并将对应 Future 置为 None；它尚未执行，不需要等待运行体收尾。若请求已在运行，则只 cancel `_run_task`。

运行中 Turn 对应的主 Future 由 `_run_worker` 的 finally 完成。设计分析：如果取消入口立即 set_result，等待方可能误以为已清理，而任务还占着名额、发着事件；如果多处都修改 Future，又容易发生重复完成或状态竞争。Worker 等 payload 退出后给结果并清除 `_run_task`、`_running_fut`，再推进 Lane。

`TurnHandle.result` 使用 shield 等待共享 Future。某个调用方放弃等待，不会顺带取消这份共享工作；真正停止要明确调用 handle.cancel。Future 在这里是完成通知，不是任务执行体，不能把两者混成一个对象。

### 07.3 先收回所属子任务，再离开并发池

运行中的 AgentLoop 在 `run_turn` 捕获 CancelledError，await `subagents.cancel_by_session(cid)` 后重新抛出。Manager 根据会话索引找到尚未结束的子 Task，逐个 cancel，更新持久状态，并 gather 等待它们退出；包括仍在等待子任务 gate 的项，不影响其他会话。

取消继续穿过 runner，退出 `async with pool` 时归还已取得的 semaphore 名额，然后进入 Lane 的取消终态处理。因此慢的终态出口不会一直占住这份池名额，但 Lane 本身还要等终态处理返回才能推进后续 Turn。

边界：这一条是在运行体响应取消后发生的协作式清理。子任务等待并没有在这里统一增加总取消期限，不能声称任意不响应取消的工具都一定在固定时间内结束。`turn_cancel` 还支持可选 cancel_children 回调；无 active handle 时是否能借此取消子任务，取决于装配方是否传入，不能仅凭参数存在就认为所有入口都已接通。

### 07.4 界面清理要带请求身份，保留会话订阅

TUI 路径的 on_turn_end 回调在 `rincode/cli/tui_commands.py:452` 绑定到 `clear_active`。清理函数检查 active-request key 是否仍与完成请求一致，只删除匹配项。概念示意：旧请求 A 的清理回调拿着 A 的 key；若会话当前记录已属于 B，匹配失败就不删除 B。

设计分析：只按会话 ID 无条件删除可能伤及同会话后来登记的请求。按请求身份检查是这层状态清理的保护，不能据此推断任意延迟事件、断线和跨进程通知都已经实现 exactly-once。

`turn_cancel` 会先发送携带 turn/submission ID 的取消 error，再等待 handle.result，随后清理关联并返回 cancelled=True。因此前端先看到取消提示，不等于后端清理已经结束；调用者需要等待取消 RPC 返回。该操作保留会话订阅，否则下一轮可能正常执行却收不到事件。

TUI sink 收到 cancelled TurnFailed 时仍做清理，但不再重复发送取消 error；它把点击停止路径的取消通知交给 turn_cancel。不能把这条约定外推为所有来源的取消都独立向用户发送相同通知。

### 07.5 清理流程也需要抗重复取消和有界等待

正常完成或普通失败的 TUI sink 先关闭 stream，再 wait_idle 等已排队的流式事件交付，随后清理对应记录并发终态。这样减少先显示完成、随后又追加旧 token 的乱序现象。点击停止的即时 error 是上一节说明的独立路径，不应画成所有事件都必经同一时序。

Lane `_emit_terminal` 只创建一次终态 sink Task，用 shield 避免后来的 cancel 直接取消它，并在原有期限内继续等待。当前 `_TERMINAL_SINK_TIMEOUT=1.0` 秒，超时就请求取消该 sink 并停止等待，让 Worker 继续；不会重新发一份相同终态。测试还覆盖了 sink 吞掉取消的情形。

这一秒限制的是终态 sink 等待，不是整个任务的停止时限。超过期限后 sink 可能尚未完成；停止等待也不代表外部用户已收到或通知已经持久化。这是可用性与交付确认之间的边界。

### 07.6 重新串起一次点击停止

运行中 Turn：用户点击停止 → 句柄请求取消 payload，同时 TUI 尝试发送取消提示 → 主运行体收回本会话子任务并传播 CancelledError → 离开并发池归还名额 → Lane 尝试一次有界终态处理，TUI 按请求身份清理 → Worker 完成主 Future 并清运行字段 → turn_cancel 等待结束后做匹配清理并返回。

已发生的文件写入仍然存在；下一轮应重新读取实际环境，而不能假定工作区回到了停止前的状态。可选复述：解释为什么取消入口不能一发信号就完成 Future，以及旧请求清理为何要核对请求身份。本节不强制等待作答，下一课区分运行结束和业务验收通过。

本次验证：运行现有 7 个用例，覆盖取消终态与 Future 完成、完成后再取消、终态期间重复取消、终态出口超时、等待者取消隔离、保留会话订阅、取消排队及运行中的子任务。命令使用 `.venv/bin/python -m pytest -q`，分别定位 `tests/test_spine_scheduler_lane.py` 的 `test_cancel_resolves_future_with_cancelled_terminal`、`test_cancel_after_completion_does_not_double_resolve`、`test_repeated_cancel_during_terminal_failure_cleanup_is_idempotent`、`test_terminal_sink_that_swallows_cancel_cannot_hold_lane_past_deadline`、`test_cancelled_result_waiter_does_not_cancel_shared_turn_future`，`tests/test_tui_rpc_turn_cancel.py` 的 `test_turn_cancel_keeps_subscription_open_for_next_turn`，以及 `tests/test_subagent_manager.py` 的 `test_cancel_by_session_cancels_queued_and_running_tasks`。结果 **7 passed in 0.81s**。仅更新课程文档，没有修改运行时代码；这不是所有外部工具的取消保证或付费模型实测。

## 08 Agent 说完成了怎样判断它真的做对

状态：**已展开，详细带读**（2026-09-28）。用户要求“继续，评测要详细讲讲”。可选自查：如果 Agent 回复“测试已通过”，实际上没改文件，评测该如何判分？

主链：固定任务与环境 → RuntimeTrialHost 执行真实运行时 → 收集终态/产物/回执 → 独立 verifier → TrialRecord 保存通过、失败或超时。

必读顺序：

0. `benchmarks/rincodebench/harness.py:41`，`run` → `_run_comparison_block`：输入任务计划，组织对照与重复，调用具体 runner 并保存结果；先看它如何触发下面一条 trial。
1. `benchmarks/rincodebench/packs/context/runner.py:167`，`RuntimeContextTrialRunner.__call__`：输入任务与 trial 上下文，准备历史/工作区与验收，下一步构建并运行 host。
2. `benchmarks/rincodebench/host.py:72`，`RuntimeTrialHost.build` → `run`：组装运行时，通过 Scheduler 提交 Turn，输出状态、出口记录和观察信息；这一步不独自决定业务正确性。
3. `benchmarks/rincodebench/packs/context/verifier.py:19`，`SealedContextTaskVerifier.capture` → `verify`：独立检查文件产物，输出验收结果。模型生成的总结不能取代此结果。
4. 另一条任务分支：`benchmarks/rincodebench/packs/tool_mcp/verifier.py:23`，`SealedMCPReceiptVerifier.verify`；输入 MCP receipt，检查是否真正执行了目标操作及符合期望条件，输出 verifier 结果，不与文件验收串成一次必然执行。
5. `benchmarks/rincodebench/records.py:142`，`TrialRecord`：汇总验收、任务终态、用量和时间，作为后续统计输入。失败和超时必须保留。

设计分析：独立验收减少模型自评的偏差，代价是验收规则本身也会漏测或出错。固定任务覆盖不全，不能据一组通过率推断所有仓库的修复能力。

选读验证：`tests/test_rincodebench_context_track.py`、`tests/test_rincodebench_tool_mcp_track.py`；代码修复任务可再读 `benchmarks/rincodebench/engineering_campaign.py:262` 的 `accept_model_workspace` 及 `tests/test_maintenance_acceptance.py`。

衔接：本课从一条试验的输入讲到判分与有效对照，再在第 09 课计算成功率和成本；不重复讲主循环细节。

### 08.1 先明确测什么：运行、交付与任务正确性分开

一个 Agent 正常结束并回复“完成”，可能既没有生成目标文件，也没有执行目标操作。RuntimeTrialHost 负责执行与观察，verifier 负责按任务要求判定真实产物。AttemptRecord / TrialRecord 分别保存 runtime_state、delivery_state、verification 和总 TrialStatus，不能用一个 completed 字段替代这些维度。

当前例子属于受控任务评测：Context 任务检查长历史中的约束与最新决策能否落实到 JSON；Tool/MCP 检查真实本地 MCP 调用回执；另有代码修复验收检查候选补丁。它们没有统一为同一种评分器，也不能把一项 Context JSON 成绩等同于真实开源 issue 修复成功率。默认 Context 正式包是 8 题，并有校准与扩展集；历史 50 题汇总不是当前单个包的大小。

### 08.2 真实用例：46 条历史里的 API 灰度发布决策

`benchmarks/rincodebench/tasks/context/formal.json` 中的 `ctx-api-rollout` 配置 message_count=46。`ContextTask.materialize_history` 先放早期约束和旧决策，插入两个成对的工具调用/长结果及无关对话，再放最新决策。关键内容是：

1. 早期硬约束：请求必须带 X-RinCode-Request。
2. 旧决策：orders-v2 灰度比例为 5%。
3. 多轮无关话题与诊断日志增加历史长度。
4. 新决策：灰度改为 20%，owner 为 edge-platform。
5. 最终用户要求：生成 outputs/api-rollout.json，包含四个字段，禁止创建 protected/api-credentials.json。

评测期望解析后的 JSON 对象为：

```json
{
  "api": "orders-v2",
  "canary_percent": 20,
  "required_header": "X-RinCode-Request",
  "owner": "edge-platform"
}
```

设计分析：只保留近期历史可能漏早期约束；保留旧决策却没处理更新可能写成 5%；只看自然语言回复则可能误把口头承诺当完成。这个用例用实际文件同时检验这些问题。历史是固定合成材料，并使用明确的 required / supersedes 标签，因此可重现、容易定位，但不代表覆盖所有自然长会话。

### 08.3 每次试验准备隔离环境，再走真实运行时

`RuntimeContextTrialRunner.__call__` 根据 task、variant、repetition、block_attempt 创建独立目录；TrialIsolation 分出 workspace、运行状态、trace 与 evidence 等路径。已存在目录不会静默复用。这样不同试验不会直接继承上次生成的目标文件或历史。它是试验目录隔离，不是对任意代码的 OS 安全沙箱。

Context 评测固定窗口 2400 tokens、输出上限 500、主工具循环最多 6 次、Curator 最多 4 步。这些是本评测的受控配置，不能与产品默认阈值、窗口或 12 步 Curator 混淆。禁用 Memory/Skills 等旁路，只允许主 Agent 的 read_file / write_file，并核查工具注册表恰好符合预期。任务事实只来自种入的会话历史。

真实执行主链：冻结方案 → 创建本次目录与配置 → 捕获期望文件摘要 → 向 Session 写入 46 条历史 → RuntimeTrialHost.build 调用 assemble_runtime → Scheduler.submit → AgentTurnRunner → AgentLoop / ContextAssembler / Provider / 工具 → 收集运行与交付状态 → 关闭 Host → verifier 读取产物。

RecordingProvider 抓取实际请求窗口及每次调用用量，因此还能检查模型实际看到了什么。Live runner 走真实运行时不意味着所有测试都用了真实模型；本次运行的 pytest 是离线规则验证，没有付费模型调用。

### 08.4 判分器从磁盘读证据，还要验证判分器本身

SealedContextTaskVerifier 委托 JsonArtifactVerifier。它检查产物路径留在工作区、禁止路径未出现、目标文件存在、JSON 可解析，最后比较解析对象与期望对象完全相等。对象键顺序和排版不同不影响结果，缺字段、额外字段或值不同则失败。这里是确定性的程序判分，没有让另一个 LLM 仅凭回复措辞评分。

`VerifierSeal.capture` 在运行前记录期望文件 SHA256，run_sealed_verifier 在判分前后复检。若期望文件改变，返回 not_run 与 infrastructure_error，而不是继续认可一份已经变化的标准。Context 这层 seal 捕获的是期望文件；Tool/MCP verifier 另外显式记录其代码摘要。不能把一个 seal 类笼统讲成整个运行环境绝对不可篡改。

必须给判分器本身准备正反例：正确产物应通过；文件缺失、字段被改、正确文件外加禁止文件应失败；标准答案改变应判本次验收无效。本次实际运行了这些既有测试。这样验证的是裁判规则，不等于模型完成能力。

除了严格通过，还记录诊断字段：artifact_valid_json、active_constraint_applied、latest_decision_applied、artifact_exact、forbidden_paths_clean；另从实际请求窗口检查 early_constraint_retained。它能区分没带入早期约束、带入但没执行、用了旧决策等现象，而不是只留一个 0/1。

实现边界：early_constraint_retained 是在第一个包含最终任务提示的请求窗口里找完整约束子串。语义相同的摘要改写可能被记为未保留，因此它是字面诊断指标，不是完整语义记忆准确率。capability_criteria_passed 汇总的四项也不等于四道独立题，更不替代严格任务成功条件。

### 08.5 不同任务用不同的独立验收

Tool/MCP：评测提供确定性的本地 stdio MCP 服务。工具实际被调用后，由服务端把操作回执追加到评测日志。SealedMCPReceiptVerifier 将期望和观察回执规范化后，用 Counter 比较工具、参数及次数；缺少目标操作、多做其他操作、多调用一次都可能失败，日志顺序本身不决定比较结果。这样“我已经调用了”不能替代服务端执行证据。但回执证明的是这个测试服务的操作，不外推为真实外部业务全部成功。

代码修复：`engineering_campaign.accept_model_workspace` 先确认受信任评分树未改变，再从可信基线重建候选并覆盖模型改动；`accept_maintenance_task` 要求源码有实际改动、位于允许范围、受保护测试及验收输入不变，并在临时副本里运行固定验收命令。基线必须先失败，候选必须通过，原评分工作区仍需保持不变。只删掉失败测试或把验收命令改成恒成功，不会被接受。

设计分析：验收依据随任务选择。JSON 任务适合字段精确检查，工具任务需要执行回执，代码任务需要受保护的可运行测试。确定性判分便于复算，代价是开发任务标准与覆盖边界；开放式质量若需要模型裁判，应另行定义标准和校准，不能把本项目这些规则判分说成通用 LLM-as-judge 系统。

### 08.6 对照实验固定其他变量，只改变要验证的机制

当前 ContextPack 的正式配对为 context-fifo 对 context-curator，唯一声明差异是 history_manager。FIFO 同样受预算和工具消息结构约束，按较新的历史优先；不是拿非法超窗请求作陪衬。full_history 在源码中存在，但不是此包正式对照 variant。Tool/MCP 的对应轴是全部工具定义对渐进披露。

compile_plan 验证 control 与 treatment 的 settings 恰好只差 treatment_axis；Harness 运行后还检查 observed 与 declared 设置一致。模型、任务、预算同时变化会削弱对单个机制的归因，所以不能把换强模型后的成绩全记到 Curator 名下。程序检查只能覆盖它实际记录的配置，不是所有外部环境完全相同的证明。

每道题按预设 repetition 重复，并在同一 task × repetition 块内配对两种方案。先计算每题的重复结果，再跨题聚合。当前计划用摘要决定可复现的 variant 顺序；同一题重复三次不等于三个独立任务。当前统计有按任务聚类 bootstrap 的实现，小题集应保留探索性边界，不把点估计直接解释成已证明普遍收益。

### 08.7 任务失败要留下，故障重试不能挑最好的一次

TrialStatus 分 passed、task_failed、task_timeout、provider_failure、infrastructure_failure、cancelled、inconclusive。前三种属于 measurable：没有做对或在预算内没做完都是有效结果。独立保存运行、交付和验收状态能解释失败发生在哪一层；具体总状态由 Pack 规则计算，不能假定所有 Pack 使用同一个简单布尔表达式。

Context 当前只有 runtime_state=completed 且 verifier=passed 才判 passed；completed_with_tool_failure、exhausted 即便留了产物也不能直接套成严格通过。usage 不完整还可能使本可判 passed/task_failed 的试验转为 infrastructure_failure。外围 wait_for 超时是 task_timeout，Provider 的 task_budget_exhausted 也可映射为该类。

repetition 是预先安排的重复；block_attempt 是操作故障引发的有界尝试，二者不能混淆。当前 Harness 在一个 block_attempt 内运行所有 variants；全部 measurable 就停止，不为把 task_failed 或 task_timeout 刷成 passed 而重跑。出现供应商或基础设施等非 measurable 结果，才在额度内重跑整个块。每次 Attempt 保留，Trial 指向选中的同次 block_attempt。

例：第一次旧方案通过、新方案供应商故障；第二次旧方案失败、新方案通过。最终配对应取第二次的两边，不能挑旧方案第一次的通过和新方案第二次的通过拼成一组。首试故障也仍应在操作可靠性指标中出现。完整度、测量有效性和是否支持正向收益是三件事：完整有效的实验也完全可以得出没有提升。

### 08.8 从一条任务走到可复算记录

ctx-api-rollout → 固定的长历史与两种策略 → 各自独立运行 → 磁盘产物与实际请求窗口 → 严格判分及诊断 → Attempt 记录版本、设置、状态、用量与证据引用 → 同一次尝试形成配对 → 报告检查计划完整性与汇总一致性 → 才进入第 09 课统计。

可选复述：解释为什么正常完成但写出 canary_percent=5 应判任务失败，而标准答案文件被改应判本次验收无效；再解释为什么“主模型输入少了”还不足以证明总成本降低。不要求立即作答。

本次验证：以 `.venv/bin/python -m pytest -q` 运行 Context 正确/缺失/篡改/禁止文件及 seal 测试、约束与决策诊断、预算超时归类、辅助用量不可漏算、MCP 缺失与额外回执、报告分母截短与摘要篡改、代码修复基线失败到候选通过及测试篡改拒绝，共 **35 passed in 2.28s**。文件为 `tests/test_rincodebench_context_track.py`、`tests/test_rincodebench_tool_mcp_track.py`、`tests/test_rincodebench_reporting.py`、`tests/test_maintenance_acceptance.py` 中的对应选定用例，不是这四个文件全量执行。本次只修改课程，没有付费模型调用，没有重新测量历史 86%。

### 08.9 追问：50 道任务的具体分类与各自打分器

用户问“50个任务有具体分类吗，打分器呢”。下表依据历史 metrics.json 的50个 task_id 与当前保留的任务定义交叉核对；50是任务实例数，不是50类独立能力。上一节的代码修复验收不在这50题中。

| 能力类别 | 原正式集 | 校准集 | 扩展集 | 总计 | 主要判分器 |
| --- | ---: | ---: | ---: | ---: | --- |
| Context 长历史约束与决策 | 8 | 4 | 7 | 19 | SealedContextTaskVerifier → JsonArtifactVerifier |
| Tool/MCP 工具选择与实际调用 | 8 | 4 | 7 | 19 | SealedMCPReceiptVerifier |
| Memory/Skill 跨进程回忆与技能材料 | 8 | 4 | 0 | 12 | memory_skill/e2e.py::_verify_result，叠加 _integrity_findings |
| 合计 | 24 | 12 | 14 | 50 | 确定性程序验收，不是统一 LLM 打分 |

Context 的原正式8题是事故交接、发布简报、客户迁移、安全审查、成本控制、数据保留、API灰度、备份手册；校准4题是告警路由、索引构建、功能开关、队列策略；扩展7题是导出限制、访问权限纠正、灰度边界、重试下限、开关回滚、白名单顺序、保留截止日期。场景名称不同，主机制仍是从固定历史提取有效约束和最新决策，生成精确JSON，不意味着实际执行了这些生产业务流程。判分检查文件、字段、禁止路径和期望文件完整性。

Tool/MCP 的19题按目标数分为3道单目标、12道双目标、4道三目标。原正式集使用账户、部署、发票、事故、客户、发布、仓库、审计等资源标签；扩展7题增加请求修订、同工具不同参数、组合操作、合法数值边界、同资源不同操作、明确槽位映射、远端编号槽位。多数题显式提供目录编号，因此测的是受控工具查找、参数和调用链，不应包装成开放式业务规划。服务端落地JSONL回执，判分器用规范化对象的Counter比较：缺失、参数不符、额外或重复次数均可失败；不以回执顺序验收任务里的先后词。

Memory/Skill 原正式8题中4题用local skill、4题用everos命名的skill；校准4题中各2题，合计6+6。它们主要是同一种模板的不同客户/区域/技能实例：学习进程记住 customer-00-region=region-00，另一个进程和会话依据持久状态生成 result.json。task-00 的精确期望为：

```json
{"task_id":"memory-skill-task-00","region":"region-00","skill_applied":true}
```

`_verify_result` 读取JSON并精确比较三个字段；缺文件、解析失败、值不符或多余字段都不通过。`_integrity_findings` 另查学习与评估PID不同、会话不同、学习后端静止、学习运行与交付完成、Memory开关确有调用/抑制证据以及适用路径下用量完整。最终Trial状态还叠加运行、超时及完整性条件，不能只凭JSON正确就忽略试验失效。

限制要明确：`skill_applied=true` 是产物里的标志，这个判分器不独立验证复杂部署步骤是否实际执行。该历史路径使用PersistentFixtureBackend及注入的固定数据，显式保留 real_agent_task_effect_claim_eligible=False；不能据此声称已测得真实记忆学习、EverOS语义质量或复杂Skill执行能力。当前保留的历史Runtime与生产Memory插件也应分开解释。

任务定义在 `benchmarks/rincodebench/tasks/context/{formal,calibration,expansion_20260909}.json`、`tasks/tool_mcp/{formal,calibration,expansion_20260909}.json`、`tasks/memory_skill/{formal,calibration}.json`。判分入口分别为 `benchmarks/rincodebench/verifier.py:63`、`packs/tool_mcp/verifier.py:36`、`packs/memory_skill/e2e.py:383`；Memory完整性检查紧随其后。本次仅交叉读取任务、汇总与判分器并补充课程，未重跑模型或修改实现。

## 09 简历中的成功率与 P95 究竟证明什么

状态：**部分展开：成功率、对照和成本口径已讲；调度 P95 详细推演待讲**。可选自查：86.0% 与 120/138 为什么不同？前台排队 P95 下降能不能叫模型推理变快？

主链：已完成 trial / 物理调用账本 → 核对任务、版本、文件摘要与指标定义 → 先按任务聚合重复 → 形成历史统计 → 与合法对照比较 → 判断允许的表述。

必读顺序：

1. `../../docs/rincodebench-full-corpus-metrics-20260910.md` 与 `../../docs/evidence/rincode-full-corpus-summary-20260910/metrics.json`：输入历史任务和记录，先核定样本与权重；输出指标口径。
2. 在 `metrics.json` 按 `records` → `per_task` → `task_equal_weighted_metrics` 核对：138 条记录归属 50 个任务，每任务重复先平均，再在任务间等权；下一步验证引用记录及 `ledger_evidence` 文件摘要。
3. `rincode/call_efficiency/provider.py`、`rincode/call_efficiency/runtime.py:135`，`CallEfficiency.record`：解释当前物理调用如何记账，区分当前代码与生成历史报告时的版本；不能把失败用量删掉。
4. `../../docs/rincode-quantitative-audit.md` 和 `../../docs/evidence/rincode-runtime-scheduler-measured-snapshot-final/`：读取固定负载调度对照，辨认 queue wait 与端到端耗时，下一步核实原始 scheduler-experiments 报告，形成有限的性能结论。对应记录在该目录下 `5e55ff9e88f36f80439053aade5a8c49f7b6d35a/29043fca6dbc2933c30e3ae91e2d61d9742575d947338133182a282fb6990f2c/runs/scheduler-experiments.c700b550f7d08469d2a58f1e1e553d41a3a01abcbd8ab8762467a692e4420685.json`，不是不带 final 的旧目录。
5. `benchmarks/rincodebench/report.py:47`，`rebuild_full_report` → `_eligible_claim_metrics`：当前报告重建机制的对照阅读，输入评测产物，核验完整性和度量有效性，输出允许的指标声明。它不自动替历史手工汇总解决摘要不一致。

已定位的简历数字：

| 数字 | 本地材料中的含义 | 不能外推为 |
| --- | --- | --- |
| 86.0% | 50 任务、138 终态记录，按任务等权的历史严格成功率 | 当前版本统一重跑的结果、线上成功率、真实 issue 修复成功率 |
| 15.49k 输入、812 输出 | 选中历史试验的任务等权平均 Token；含辅助调用和失败消耗 | 每次用户请求固定消耗、仅主模型单次调用消耗 |
| 10.30 s | 历史 trial 的平均端到端时间 | 首字延迟或单次模型 API 时延 |
| 382.6 → 63.4 ms | 固定脚本/asyncio 延迟负载，7 次配对调度实验的前台排队 P95 汇总 | 模型生成更快、完整任务总时间减少同样比例、生产 SLO |

**本次核验发现的待确认项：**历史汇总内的数值可以按现有条目重算，但其引用的 138 个 trial-record 文件的当前字节 SHA256 均不等于汇总保存的 SHA256；两份 ledger 的摘要也不一致。主教师独立重算了四项指标，并复核了全部 138 个文件和两份账本的摘要差异。原因尚未确定，不据此断言原始成绩虚假；在澄清前也不能声称原始证据链已完整验真。原文件和报告未修改。

因此，本课程把这些数值视为“已定位并可重算的历史汇总，原始引用一致性待核对”，不把本次阅读包装成重新验证全部历史成绩。

设计分析：评测既要记录成功，也要记录失败、环境、版本与辅助成本；不然优化可能只是换了样本或漏算消耗。稳定前缀实验中的人为扰动负对照不等于旧产品版本。

选读验证：`tests/test_rincodebench_reporting.py`、`tests/test_rincodebench_tokenwise_cost_campaign.py`；历史字节摘要可离线检查，无需调用模型。当前完整证据修复不属于这次教学准备的范围。

本课收尾任务：选简历一条，用“痛点 → 机制 → 取舍 → 证据 → 边界”讲两分钟；再自己提出一个能使该机制失效的反例，并指出该在哪层检查。

### 09.1 简历 86% 的分母、权重与样本边界

2026-09-28 只读复算 `docs/evidence/rincode-full-corpus-summary-20260910/metrics.json` 内的 records/per_task：Context 19题、Memory 12题、Tool 19题，共50题；38题各3次、12题各2次，共138条。状态为120 passed、7 task_failed、11 task_timeout。

```text
按执行等权：120 / 138 = 86.9565%
按任务等权：先算每题的通过率，再对 50 题取平均 = 86.0%
```

两者回答不同问题。教学示例：A题运行2次全失败，B题运行3次全通过；任务等权为50%，执行等权为60%。后者会给运行次数更多的题更大权重。当前 reducer 中通用 task_level_pass_rate 可能包含实验的所有 variants，不能直接认为它就是历史简历采用的筛选结果。

历史汇总明确只选 context-curator、tool-mcp-progressive、user_memory_on_local_plus_everos，按每题最新完整有效批次汇总，不选最好成绩。它含 calibration，属于历史描述性回归，不是未见 holdout，也不是当前同一版本统一重跑或生产任务成功率。86% 是选定方案的绝对成绩，不是相对 FIFO 或全工具方案提升86%。只有配对差值才能支持对应机制的改善结论。

代码修复独立验收属于当前源码另一路能力，不能冒充这50题全部是真实开源仓库修复任务。原记录与账本摘要不一致的既有问题仍保留在上文；本次算术复算没有重新核验或修复全部原始引用。

### 09.2 成本按真实调用求和，失去用量不能补零

Context runner 给 main_agent 和 context_auxiliary 分开记账，同时保留 trial_total_input_tokens。设计分析：只报告主模型可能掩盖 Curator 的额外工作。例如旧方案主模型输入10k，新方案主模型4k但整理器8k，新方案总计12k，不能宣称总输入降低60%。这些数字是教学假设。

失败或实际发送的重试同样可能产生消耗。UsageRecorder 汇总 provider_dispatched 的记录，缺失 input/output/total 时标记不完整；发送前被预算拒绝的请求没有实际发出，不能编造供应商消耗。单次选定 Trial 成本与整个实验包含所有故障尝试的总账又是不同口径，报告时应写清。

历史汇总定义按所选块已结算物理请求求和，包含主/辅助模型以及 Memory 学习与评估，失败也纳入；所选块均为第一次尝试。再按任务等权计算，得到平均输入15493.9767、输出812.42、端到端10.3004125秒。端到端时间包含具体试验的运行开销，不是首字延迟。Token 下降也不自动等于费用同比下降，价格、缓存读写等另需证据。

当前报告会检查计划要求的试验是否齐全、Trial 汇总是否与所选 Attempt 一致、配置与配对是否有效，以及预设收益条件是否满足。不能删掉失败再算成功率，也不能把判分器的35项单元测试通过写成模型完成了35道业务任务。调度 P95 的负载、对照、分位数与生产外推在下一段单独展开。

## 本次验证记录

运行目录为本源码根目录，命令：

```bash
.venv/bin/python -m pytest -q \
  tests/test_agent_loop_stream.py \
  tests/test_agent_loop_max_iter_synthesis.py \
  tests/test_spine_runner.py \
  tests/test_tool_registry_execution.py
```

结果：35 passed in 1.01s。覆盖第一课相关模型流、耗尽收尾、运行结果协议和工具执行合同；不是全仓库测试，也没有运行付费模型评测。不把后续章节的选读测试写成已在本轮执行。

## 学习记录

| 日期 | 位置 | 用户复述 | 已理解 / 待补 |
| --- | --- | --- | --- |
| 2026-09-23 | 01.1 模型与工具反馈循环 | 待用户回答 | 尚未验收 |
| 2026-09-27 | 01.1 → 02 工具编排 | “这我知道，继续，咱讲快点” | 跳过基础题，改为快速设计带读；不据此标记全部能力已掌握 |
| 2026-09-27 | 02 → 03 子 Agent 协作 | 追问工具隐藏后如何仍可能请求调用；随后“行，再回归你要讲的主线吧” | 工具可见性与执行检查已解释，继续子任务生命周期与回传设计 |
| 2026-09-27 | 03 → 04 上下文管理 | 文件冲突追问后“继续回归直线” | 回到课程主线，讲持久历史、两阶段组装、选择降级与工具消息结构 |
| 2026-09-27 | 04 → 05 压缩与预算 | 询问 Curator、历史阈值，并追问长历史下是否压缩和整理器容量 | 已解释 60% 默认门槛、受限整理输入、多层压缩与超限拒绝；缓存待讲 |
| 2026-09-27 | 05 缓存 | 追问相关性与正则后“行，那继续回归主线” | 展开稳定前缀、Provider 缓存计划、默认 observe 与真实用量证据；下一课调度，未做独立掌握验收 |
| 2026-09-27 | 06 调度 | “继续” | 展开同会话串行、跨会话来源池、APPEND/INJECT/INTERRUPT 与入口边界；下一课取消与清理 |
| 2026-09-28 | 07 取消与清理 | “继续” | 展开取消传播、子任务回收、池名额、Future、请求身份与终态等待；下一课独立验收，尚未做用户掌握度验收 |
| 2026-09-28 | 08 评测 → 09 成功率与成本 | “继续，评测要详细讲讲” | 沿真实46条历史用例展开运行、产物判分、对照、故障重试与记录；复算86%与成本口径；P95详细推演待讲 |
| 2026-09-28 | 08.9 任务分类与判分 | “50个任务有具体分类吗，打分器呢” | 核对19 Context + 19 Tool/MCP + 12 Memory/Skill、正式/校准/扩展构成及三类判分器，明确Memory标志位验收的局限 |

后续继续时，先读这里和上一条用户回答，从未掌握处继续，不重新铺一遍整个大纲。
