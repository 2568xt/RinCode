![RinCode](docs/brand/banner.svg)

**RinCode 是面向开发者的编程助手。** 输入问题描述或报错日志，在本地仓库定位可能要改的文件。可以在终端或桌面端继续编辑代码、运行测试，也可以在独立副本中验证改动，审阅差异后导出 Git 补丁。

[代码定位](#代码定位) · [离线体验](#离线体验) · [变更审阅指南](docs/examples/review-workflow.md) · [网关容量](docs/examples/gateway-admission.md) · [快速开始](#快速开始) · [桌面运行](#桌面运行) · [开发与验证](#开发与验证)

## 40 秒认识 RinCode

[![RinCode 宣传片：从一句想法，到下一次提交](https://github.com/2568xt/RinCode/releases/download/promo-2026-09-26/cover.png)](https://github.com/2568xt/RinCode/releases/download/promo-2026-09-26/RinCode-promo-1080p.mp4)

**从一句想法，到下一次提交。** [查看 / 下载宣传片](https://github.com/2568xt/RinCode/releases/download/promo-2026-09-26/RinCode-promo-1080p.mp4) · 40 秒 · 1080p · 原创配乐

<sub>使用真实桌面界面与示例会话，输入和代码执行镜头为动效演示。</sub>

![RinCode 桌面：项目会话树、对话与 Markdown 表格](docs/desktop/screenshot.png)

<sub>当前桌面界面，使用独立演示项目与示例会话。原创标识与图标见 <a href="docs/brand/README.md">品牌资产</a>。</sub>

<details>
<summary>更多界面：开始任务、选择模型、搜索与归档</summary>

<p>
  <img src="docs/desktop/welcome.png" alt="居中的任务输入区" width="49%">
  <img src="docs/desktop/model-picker.png" alt="按提供商分组的模型选择器" width="49%">
</p>
<p>
  <img src="docs/desktop/conversation-search.png" alt="跨项目搜索会话标题与正文" width="49%">
  <img src="docs/desktop/conversation-archive.png" alt="查看与恢复已归档对话" width="49%">
</p>

</details>

## 代码定位

安装后，在 Python 项目根目录运行 `rincode locate`。例如在本仓库定位负责取消子任务的代码，可以执行下面的命令。检索过程无需模型服务。

```bash
rincode locate "cancel_by_session 取消会话后子任务仍在运行" --limit 3
```

结果列出候选路径、匹配的函数或类及其定义行。也可以用 `rincode locate - --json` 从标准输入读取报错信息。默认 Agent 可调用 `locate_code`，同一运行实例的后续查询会复用未变化文件的索引。

在 SWE-bench Verified 的 500 个问题上，前五个候选中至少包含一个实际修改文件的题数由 BM25 基线的 326 个升至 423 个。该结果只衡量文件定位。[评测方法、局限与复现步骤](benchmarks/locator/README.md)。

## 验收一份 Git 修改

维护者已经能复现故障时，可以把测试、允许修改的文件和验收轮数写入独立清单。运行 `rincode maintain gate` 检查同一份 Git 差异，逐轮对照旧版与新版。旧版复现不稳定、测试超时或运行期间输入有变时，输出“证据不足”。验收通过后仍需人工评审。

这个命令不调用模型，也不会替你批准、提交或合并变更。仅在明确可信的项目中使用本机执行。详见[验收清单和退出码](docs/examples/review-workflow.md#多轮验收)及[历史修复与失败重试对照](benchmarks/repair_gate/README.md)。

## 离线体验

在 macOS 上准备好 Python 3.12、uv、Git、Node.js 22.12+ 和 npm。首次在源码根目录安装依赖后，演示可离线运行，不需要模型密钥。

```bash
uv sync --frozen --python 3.12 --extra dev --extra channel-feishu
npm --prefix ui-desktop ci
make review-demo
```

一个 Webhook 接收服务误把两个团队的同编号事件当成重复消息。内置脚本使用受限工具生成补丁，运行修改前后的验收，停在桌面审阅页。可以查看差异、驳回或同意导出。演示项目和状态目录独立，原项目文件保持不变。

在可信的完整 Git 仓库，还可以运行两项真实代码回放。它们会在本机执行所选的源码和测试，不连接外部渠道或模型。

- `make review-feishu` 对比一次未通过的 Qwen3 4B 历史补丁和通过的飞书关停修复。需安装 `channel-feishu` 扩展。桌面会展示同一套测试对两份候选的判断。
- `make review-replay` 复现模型目录缓存的并发写冲突，查看工作区修复如何避免两个写入者争用同一临时文件。

详见[维护者操作指南](docs/examples/review-workflow.md)。日常可导入候选目录或 Git 补丁，也可以明确选择 `--use-model`。本机验收需信任代码，符合约束的 Python 任务可选独立 BoxLite 虚拟机。

## 可以做什么

- **控制网关积压**。前台、后台和单会话分别限制未完成请求，忙时给出可观察的拒绝反馈。用 `make gateway-burst` 离线复现[网关过载场景](docs/examples/gateway-admission.md)。
- **审阅维护补丁**。限定可写文件，用受保护的测试先复现问题，再验证候选。批准后可导出 Git 补丁与复验回执。
- **在真实项目中完成任务**：检索代码、编辑文件、执行命令与测试，根据工具结果继续处理；支持 Web、MCP 工具和子 Agent 协作。
- **看清执行过程**：流式回复、可展开的思考与工具记录、随时停止生成；代码块与 Markdown 表格直接在对话中阅读。
- **接着之前的工作**：按项目管理已发送并保存的对话，搜索标题与正文，归档后随时恢复。移除项目入口会保留本地文件与历史。
- **使用自己的模型服务**：从已配置提供商的候选目录切换模型。桌面选择由当前项目的所有对话共用，重新连接后恢复配置默认。

## 快速开始

运行时使用 Python 3.12。macOS / Linux 在终端中执行：

```bash
git clone https://github.com/2568xt/RinCode.git
cd RinCode
./install.sh
```

安装器会准备缺少的 `uv` 与 TUI 所需的 Node.js 22，构建终端界面，并注册 `rincode` 命令。Windows 在源码目录使用 PowerShell 执行 `./install.ps1`。

安装完成后重新打开终端，进入要处理的项目目录，按向导配置模型服务与 API Key：

```bash
cd /path/to/your-project
rincode onboard --skip-memory
rincode
```

`rincode` 打开交互式终端界面；也可以用 `rincode run -m "阅读这个项目，解释任务执行流程"` 执行一次任务。首次引导会发起模型请求。当前不附带外部 Memory 实现，因此首次配置使用 `--skip-memory`；会话保存仍可正常使用。更多设置见 [首次使用指南](docs/onboarding/README.zh-CN.md)。

## 桌面运行

桌面版当前面向 macOS。准备好可在终端中使用的 Node.js 22.12+ 与 `npm`，完成上述模型配置后，在 **RinCode 源码根目录**运行：

```bash
uv sync --python 3.12
npm --prefix ui-desktop ci
npm --prefix ui-desktop run build
npm --prefix ui-desktop start
```

`uv sync` 创建桌面后端使用的 `.venv`；全局命令安装不会创建这个环境。打开应用后，点击“添加本地项目”选择工作目录，发送第一条消息即可开始。

可以构建本机 `.app`，它会记录源码路径，并使用本机 Python 环境；目前没有将 Python 与后端源码一起封装成可跨机独立安装的应用包。打包方法、模型范围及会话管理说明见 [桌面文档](ui-desktop/README.md)。

## 开发与验证

在源码根目录准备开发依赖，再运行相关检查：

```bash
uv sync --extra dev
uv run pytest -q tests/test_spine_scheduler_lane.py tests/test_maintenance_acceptance.py

# 桌面检查，需先完成上面的 npm ci
npm --prefix ui-desktop run type-check
npm --prefix ui-desktop test
uv run pytest -q tests/test_desktop_server.py tests/test_desktop_models.py tests/test_desktop_history.py

# 不调用模型的评估冒烟检查
uv run python -m benchmarks.rincodebench --mode smoke
```

RinBench 根据文件产物、工具回执和回归结果验收任务，并记录用量与耗时。评测方法见 [RinBench 文档](benchmarks/rincodebench/README.md)；桌面真实模型验证见 [桌面文档](ui-desktop/README.md#开发验证)。真实模型任务与验证会使用你配置的服务，并可能产生 API 费用。

运行时可靠性、长任务连续性、上下文预算和 Coding Agent 维护评测的设计与复现方法见 [工程升级方案](docs/examples/engineering-upgrade.md)。
