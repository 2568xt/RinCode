# 维护者指南 · 从缺陷报告到可复验的补丁

RinCode 可以处理一个已有复现步骤的小型缺陷。维护者选定基线文件、测试和允许修改的范围。模型或提交人给出一份改动。系统先检查旧版能否复现故障，再把补丁应用到另一份副本并执行同一命令。审阅人检查代码和证据后，才可以导出补丁和回执。

适合单机维护、团队内的小范围试用和离线复盘。项目源码留在原地。默认状态目录包含任务说明、补丁和备注，应与源码采用相同的访问控制。没有远程审批账户、自动合并、上线或自动执行失败任务的接口。

## 三种现场演示

在完整的源码仓库根目录运行。开发环境使用 Python 3.12、uv、Git 和 Node.js 22.12+。下面的安装步骤可能访问包仓库。桌面演示已在 macOS 上验证。

```bash
uv sync --frozen --python 3.12 --extra dev --extra channel-feishu
npm --prefix ui-desktop ci
```

| 命令 | 可以观察什么 | 来源 |
| --- | --- | --- |
| `make review-demo` | 两个团队使用相同事件编号，第二条有效消息被误丢。修复后，同团队的重试仍会被去重 | 内置脚本调用真实工具，6 项检查 |
| `make review-feishu` | 关停时主循环可能在检查与投递之间关闭。点击左侧失败项，比较只匹配异常文本和释放未交付协程的差异 | 曾经失败的 Qwen3 4B 补丁和工作区修复，两份都按导入处理并重新测试 |
| `make review-replay` | 模型目录缓存并发写入导致临时文件冲突。查看不同写入者如何独立暂存、原子替换 | 本地历史版本和工作区修复 |

每次演示都创建新的临时项目和应用配置，停在人工审阅前。三条命令都不请求模型。后两条会在本机运行本仓库的测试及候选代码，需先确认仓库可信，且本地保留对应的 Git 历史。飞书案例用模拟事件循环，不连接飞书。

## 用终端走完一次交接

以下代码块按顺序在同一个 Bash 或 zsh 会话中执行。示例使用独立状态目录，只对刚生成的 Webhook 演示项目做本地测试。运行目录保持在 RinCode 源码根目录。

### 1. 预览范围和差异

```bash
lab="$(mktemp -d)"
review_cli() {
  RINCODE_HOME="$lab/state" uv run --no-sync rincode maintain "$@"
}
read_field() {
  python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$1" "$2"
}
review_cli demo --directory "$lab/example" > "$lab/demo.json"
project="$lab/example/project"
manifest="$lab/example/task.json"
review_cli plan --manifest "$manifest"
example_id="$(read_field "$lab/demo.json" id)"
review_cli show "$example_id" --project "$project" --diff > "$lab/change.patch"
cat "$lab/change.patch"
```

`demo` 已对内置样例验收一次。`plan` 只读清单，输出模型可读、可改、仅验收可见的文件，以及命令、执行环境、时间限制与摘要。`checks/run.py` 不应出现在模型可读范围里。

### 2. 作为新提案导入补丁

```bash
review_cli propose --manifest "$manifest" --request-id inbox-42-v1 \
  --task "检查事件编号在不同团队之间是否独立" \
  --patch "$lab/change.patch" > "$lab/pending.json"
change_id="$(read_field "$lab/pending.json" id)"
digest="$(read_field "$lab/pending.json" digest)"
review_cli list --project "$project" --state pending
review_cli show "$change_id" --project "$project"
```

导入后是 `pending`。同一个项目内用相同的请求编号、任务、输入、策略和来源重试，会得到原记录并带有 `replayed=true`。给这个编号换一份内容会产生冲突。再次实验请换用新的编号。

### 3. 执行验收，审阅后导出

下面的 `--trust-local` 只适用于已经核对且可以作为当前用户运行的测试和源码。普通临时目录不能隔离网络或本机资源。

```bash
review_cli verify "$change_id" --project "$project" --digest "$digest" --trust-local
review_cli show "$change_id" --project "$project" --diff
```

应看到基线退出码 1 并匹配预期失败，候选退出码 0 并匹配成功标记，两边的声明文件都保持原样。此时可通过桌面“变更审阅”或终端做一次决定。下面的批准只针对这个练习，真实任务必须实际检查差异和测试范围。

```bash
review_cli decide "$change_id" approve --project "$project" \
  --digest "$digest" --note "已检查跨团队编号与重复投递"
review_cli export "$change_id" --project "$project" \
  --digest "$digest" > "$lab/bundle.json"
cat "$lab/bundle.json"
review_cli report --project "$project"
```

需要驳回时，把 `approve` 换成 `reject`，不再执行导出。导出只生成本地 `.patch` 和同名 `.review.json`。相同内容可以重试，目标处已有其他内容会停止。导出不会运行 `git commit`、改写项目或上传文件。

### 4. 从独立副本复验

```bash
mkdir "$lab/receiver"
cp -R "$project" "$lab/receiver/project"
cp "$manifest" "$lab/receiver/task.json"
patch_file="$(read_field "$lab/bundle.json" path)"
receipt="$(read_field "$lab/bundle.json" receipt_path)"
pin="$(read_field "$lab/bundle.json" receipt_sha256)"
cp "$patch_file" "$receipt" "$lab/receiver/"
RINCODE_HOME="$lab/receiver-state" uv run --no-sync rincode maintain recheck \
  --manifest "$lab/receiver/task.json" \
  --patch "$lab/receiver/$(basename "$patch_file")" \
  --receipt-sha256 "$pin" --trust-local
```

真实交接时，接收方自行维护可信的清单、基线和运行环境，从**独立可信渠道**核对回执摘要。演示在同一台机器上从导出结果取值，只展示复验流程。能同时替换文件和摘要的人可以伪造整套材料。未接入身份签名。

| 字段 | 用于核对 |
| --- | --- |
| `digest` | 本次提案身份、策略、基线、候选和修改文件，验收、决定和导出时使用 |
| `patch_sha256` | 规范化 Git 补丁完整字节 |
| `contract_sha256` | 可移交的验收策略，允许工作区根路径不同，文件和命令约定仍需一致 |
| `receipt_sha256` | 接收方核对的回执字节，包含补丁、策略、批准事件与两份输入摘要 |
| `audit_sha256` | 当前本地事件链末端。导出会追加事件，因此可与批准时的摘要不同 |

## 接入自己的项目

先建一份独立清单。所有路径相对 `workspace`，项目根路径相对清单文件。下例与 Webhook 项目的结构一致。

```json
{
  "workspace": "project",
  "files": ["inbox.py", "checks/run.py"],
  "allowed_paths": ["inbox.py"],
  "protected_paths": ["checks/"],
  "context_paths": [],
  "command": ["@python", "-I", "-B", "checks/run.py"],
  "failure_exit_code": 1,
  "failure_marker": "cross-workspace delivery lost",
  "success_marker": "6 delivery checks passed",
  "timeout_seconds": 10
}
```

- `files` 是完整的输入快照。选择 2 至 256 个现有 UTF-8 文本文件。每个最多 256 KiB，共计最多 8 MiB。路径拼写要精确，不接受符号链接及常见敏感文件名。文件名检查无法识别写在源码里的凭据。
- `allowed_paths` 和 `protected_paths` 可以指向单个文件或以斜线结尾的目录。保护规则优先。默认只把可写文件提供给模型。`context_paths` 可以增加只读上下文，误列测试也会向模型展示测试。
- `command` 是参数数组。`@python` 在本机指运行 CLI 的 Python，在虚拟机指来宾解释器。用受保护的入口验证测试选择、断言数和预期错误，避免“没安装依赖”被视为复现成功。单次命令时限最多 300 秒。测试需要的其他包由操作者准备。
- 一次最多改 16 个文件，补丁上限 192 KiB。仅支持已有文件的内容变更。生成前先运行 `plan`，再为 `propose` 选择下表的一种来源。

| 参数 | 行为 |
| --- | --- |
| `--candidate DIR` | 项目外的候选目录，可只放按原相对路径组织的修改文件。清单外文件会被拒绝 |
| `--patch FILE` | 导入普通 Git 文本差异。在临时副本检查路径、应用并重新生成差异。除可核对的对象 ID 缩写外，差异必须一致 |
| `--use-model` | 使用当前配置的模型处理任务和可读源码，可能调用外部服务并产生费用。只有具备传输授权时才选用 |

生成可导入补丁时，提交人应在与接收方同一基线的独立工作副本中编辑，补丁输出到项目外。下面比较工作树与 `HEAD`，不要包含未授权的本地修改。

```bash
git -c core.quotePath=false diff --full-index --no-color --no-ext-diff \
  --no-textconv --no-renames --unified=3 HEAD -- inbox.py > ../inbox.patch
```

当前格式面向常规 `100644` 文本文件。邮件补丁、二进制、改名、增删、权限变动、额外说明、非标准上下文或与基线不符的差异都会被拒绝。可以改用稀疏候选目录。

模型模式复用 AgentLoop 的请求预算与工具执行逻辑。维护任务只注册 `read_file` 和 `edit_file`，操作内存快照，不加载日常会话、个人记忆和 MCP 工具。默认 `--edit-mode lines` 只改已完整读取的行，编辑后旧行号失效。`--edit-mode exact` 要求旧文本唯一匹配。模型提案默认限时 120 秒，最多 12 次循环，上下文取配置值与 32768 的较小值。生成结束仍需独立验收。

## 多轮验收

适合已经准备好复现用例、需要排除偶发通过的小型修复。先在维护者控制的清单中配置 `verification_runs`，建议先用 3 轮。多轮模式允许 2 到 5 轮，要求 `failure_marker` 和 `success_marker` 均非空且不同。原有清单不填轮数或设为 1 时，`verify` 和 `recheck` 保留单轮语义。轮数参与多轮任务的策略和交接摘要，复验时不能通过更改清单降低要求。

如果已有 Git diff，可在可信环境中直接验收。下面沿用上面导出的 `inbox.patch` 和已增加轮数的维护者清单。用 `plan` 核对输入、命令和轮数。执行前还应检查实际差异。不要让外部提交者同时控制清单、启动命令或测试。

```bash
rincode maintain plan --manifest task.json
rincode maintain gate --manifest task.json --patch ../inbox.patch --trust-local
```

`gate` 只读入声明的文件和候选差异，在全新副本中执行每一次测试。它不写审阅数据库，不调用模型，也不会批准或合并变更。若要进入审阅记录，用同一清单走 `propose --patch` 和 `verify`。接收方独立运行 `recheck`。三条路径调用同一套判定逻辑。普通临时副本无法限制本机代码访问其他资源。不要把上述本机命令直接放在接收不可信代码的公共流水线。虚拟机任务必须使用与清单一致的 `--vm-image`。

| 退出码 | 结果 | 维护者操作 |
| ---: | --- | --- |
| 0 | 每轮旧版按预期失败，且每轮新版通过并命中通过标记 | 检查用例覆盖与差异，决定是否接受 |
| 1 | 旧版稳定复现，新版仍有测试未通过 | 读失败轮次，修正后再提交 |
| 2 | 输入、执行许可、环境准备或补丁回放存在问题 | 先处理错误，不将本轮算作有效验收 |
| 3 | 证据不足，例如旧版偶尔通过、测试标记缺失、异常退出或超时 | 固定触发条件或排查环境。不能批准或导出 |

只有退出码 0 可以进入后续评审。出现其他退出码、缺失结果、命令中断或 JSON 格式不符，都应停止后续步骤。三轮最多运行六次测试命令，单次时限独立计算。环境异常可提前终止，已完成的轮次保存在 `trials` 中。旧版偶尔没有触发时仍会执行新版测试供诊断。正常结果在标准输出给出 `rincode.gate.v1` JSON，包含输入补丁原始字节摘要 `input_patch_sha256`、规范化摘要 `patch_sha256`、策略及候选摘要、旧版复现数 `reproduced` 和新版通过数 `passed`。不会把命令输出原文保存到结果中。

如果旧版三次只失败一次，新版恰好三次通过，结果仍为证据不足。此时优先用固定时钟、可控任务顺序或同步屏障建立稳定复现。如果用例本身漏掉了边界，重复执行也无法弥补。多轮模式不能替代代码评审或完整测试套件。

可以用[飞书关停案例](../../benchmarks/repair_gate/README.md)复跑一次真实事件循环的竞态。同一份代码通过了“不再抛错”检查，加入“释放未投递的协程”后才暴露遗漏。检查覆盖范围和重复次数解决不同的问题。

## 用 BoxLite 隔离 Python 验收

安装时增加 `--extra sandbox`，需要宿主机支持虚拟化。使用经核对、适用本机架构的官方 Python 镜像**平台清单摘要**。当前执行器只接受 `docker.io/library/python@sha256:` 后接 64 个小写十六进制字符。标签和多平台索引都不适用。

在自己的清单中加上 `vm_image`，使用固定形式的 `["@python","-I","-B","checks/run.py"]`，最后一项必须是已声明的受保护脚本。为 `verify` 和 `recheck` 单独传入同一个 `--vm-image "$image"`。此时不能传 `--trust-local`。旧版 `maintain accept` 不接收虚拟机清单。

以下是本次 macOS Apple Silicon 测试使用的 Python 3.12 Alpine 镜像。其他架构需要独立确认适用摘要。

```bash
image="docker.io/library/python@sha256:c26342aa191b679dec5a5487644bf0b706422596fe34947dfed43fe1ea861018"
RINCODE_TEST_VM_IMAGE="$image" make review-vm
uv run --no-sync rincode maintain demo --directory "$(mktemp -d)/example" --vm-image "$image"
```

首次宿主机可能下载镜像和运行时资源。每次基线和候选使用各自的虚拟机，限制为 1 vCPU、384 MiB 内存与 1 GiB 磁盘。禁用来宾网络，只复制声明文件，不挂载项目。执行身份为 `65534:65534`，执行前后检查身份、IPv4 默认路由和输入摘要。测试耗时只记录命令阶段，启动及回收另有超时。来宾缺少依赖、启动失败或回收异常不会触发宿主机回退。

运行时缓存默认在配置目录的 `sandbox/rv`。Unix 套接字有长度限制，路径过长时可将 `RINCODE_REVIEW_VM_HOME` 指向项目外的私有绝对短目录，规范化路径最多 62 字节。使用本地磁盘，避免多个实例共用同一活动目录。工作区、虚拟机缓存和状态数据库应彼此隔离。

## 出错时怎样处理

| 状态或现象 | 建议 |
| --- | --- |
| `generating` / `verifying` | 用 `show` 刷新。进程仍持有操作锁时不会重复调用 |
| `pending` | 核对投递来源、实际差异、命令和环境。可验收或驳回 |
| `verified` | 符合事先定义的验收条件。仍要检查遗漏的回归、依赖和业务规则 |
| `approved` / `rejected` | 审阅决定不可反转。只有前者可以导出 |
| `failed` | 看 `reason`、两边的退出码、标记和输入摘要。需要改动时提交新编号 |
| `inconclusive` | 证据不足，退出码 3。查看 `trials`，定位复现或环境问题，修正后以新编号再次验收 |
| `interrupted` | 工作进程丢失或被取消。先核对外部影响，确认后再建新请求 |
| `stale=true` | 清单或基线已经变化，不能继续验收、批准、导出。重新绑定当前版本 |
| CLI 返回 1 或 2 | 工作流已记录失败或中断通常返回 1。参数、策略冲突、环境或生成异常通常返回 2。查询时同时检查 JSON 的 `state` 与 `reason` |

本地 SQLite 以项目路径分区，短事务更新索引并追加事件，操作锁覆盖长时间模型和验收任务。并发决定以事件链头部做条件写入。进程死亡后，再次打开工作区会将失去锁的运行记录标为中断。不要把数据库放在共享网络盘。记录的校验和可发现意外损坏，拥有本机写权限的人仍可重写整份数据库。

`report` 按最近创建的 1 至 1000 个不同请求统计，默认 100。脚本、导入、真实模型分开统计。模型调用按适配器实调次数计，缺失值单列，供应商内部重试和账单另行核对。只保留测试结果字段，不在审阅记录里保存测试原始输出。即使测试通过，恶意候选仍可能绕过不完备的断言。输入前后相同也无法证明执行期间从未改写内容。

## 复现与代码入口

- `make review-core` 跑维护流程和相关单元测试。`make review-check` 还会运行历史案例、多进程竞争和桌面集成，需要安装飞书 SDK、ripgrep、桌面依赖并保留完整 Git 历史。
- `make review-stress REVIEW_WORKERS=8 REVIEW_ROUNDS=100 REVIEW_VERIFY_RUNS=3` 使用真实 SQLite、跨进程锁、Git 和固定生成器。每组进程先重复提交同一请求，再同时要求验收，最后竞争批准和驳回。测试脚本另行计数，核查每组只执行三对新旧命令，且一个审阅决定生效。默认单轮验收，可设 1 到 5 轮。此项仅检验本机并发行为。
- `uv run --no-sync python scripts/prepare_review_cases.py --directory "$(mktemp -d)/cases" --omit-reference` 生成四个缺陷的最小投影。加 `--case feishu` 单独生成第五项。历史任务依赖当前开发环境中的其他模块。参考修复通过和真实模型独立修复要分别统计。
- 入口见 [命令](../../rincode/cli/maintenance_commands.py)、[输入策略](../../rincode/maintenance/review_inputs.py)、[模型工具](../../rincode/maintenance/generation.py)、[状态机](../../rincode/maintenance/review.py)、[事件存储](../../rincode/maintenance/journal.py)、[Git 回放](../../rincode/maintenance/patches.py)、[虚拟机执行](../../rincode/maintenance/boxlite_check.py)和[交接复验](../../rincode/maintenance/handoff.py)。
- 网关运行和过载处理见[网关容量与故障处理](gateway-admission.md)。
