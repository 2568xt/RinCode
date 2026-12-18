# 多轮验收能发现哪些问题

本目录包含四种可复跑的对照。所有命令均在 RinCode 源码根目录执行，使用本机 Python 3.12 开发环境和 Git。输出目录必须是新目录。执行前请核对本机源码、候选改动和测试内容。普通临时目录不隔离网络或系统权限。

## 1. 飞书消息回调没有报错，投递失败的协程关闭了吗

使用开发环境的 `channel-feishu` 可选依赖和本机 Git 历史。不需要登录飞书。脚本会核对留存的 Qwen3 4B 改动及原始文件，再生成独立复现目录。

```bash
work="$(mktemp -d)"
.venv/bin/python -m benchmarks.repair_gate.prepare_shutdown "$work/shutdown"
.venv/bin/python "$work/shutdown/replay.py" --trust-local
```

让真实的 Python 事件循环在另一线程运行。回调确认它还在运行，创建消息协程，此时测试驱动等待循环完全关停，再让回调执行原有的跨线程投递。这样能固定触发竞态，无须按毫秒猜测时机。使用真实的通道源码和 `asyncio.run_coroutine_threadsafe`，替换外部消息和消息处理函数，不创建飞书客户端。

| 本机观察 | 是否向调用端抛异常 | 回调返回或抛错时的协程状态 |
| --- | --- | --- |
| 原版 | 是 | 已创建，未关闭 |
| Qwen3 4B 留存改动 | 否 | 已创建，未关闭 |
| 工作区修正 | 否 | 已关闭 |

两个清单使用相同的源码、改动、检查脚本和三轮策略，只改变检查条件。只看异常时两份改动都通过三轮。增加关闭检查后，留存改动零轮通过，工作区修正仍通过三轮。加 `--json` 可查看单独诊断及四组逐轮结果。诊断在取证后会关闭遗留协程，不能由此推算线上内存泄漏规模。正常投递和意外异常另有六项回归场景，见下方历史回放。

## 2. Django 反向遍历是否等于从大到小排序

Django 的 [14089 号修改](https://github.com/django/django/pull/14089)为有序集合增加反向遍历。在已经按[代码检索说明](../locator/README.md)准备好本地题目与 Git 对象的前提下，运行下列命令。准备阶段核对输入摘要，复跑同一版代码的排名，导出单个源码文件、许可证、两份改动和两种检查。

```bash
work="$(mktemp -d)"
.venv/bin/python -m benchmarks.repair_gate.prepare_django "$DATA" "$work/django"
.venv/bin/python -m rincode maintain plan --manifest "$work/django/boundary.json"
.venv/bin/python -m rincode maintain gate --trust-local --manifest "$work/django/boundary.json" --patch "$work/django/reference.patch"
```

将 `boundary.json` 换成 `sample.json`，或把 `reference.patch` 换成 `sorting.patch`，可比较四种组合。排序是刻意构造的错解。样例检查复用了上游新增测试的输入和关键断言，扩展检查还包括乱序与重复元素、空集合、字符串。两组检查都在独立脚本中运行，没有执行整个 Django 测试套件。

| 测试范围 | 降序排列的构造反例 | 参考修改 |
| --- | ---: | ---: |
| 有序输入 | 3/3 | 3/3 |
| 4 组输入 | 0/3 | 3/3 |

数字为新版通过的轮数，旧版均三次复现。只有加入区分两种行为的输入，才能发现业务规则不符。单纯增加轮次无法补齐漏测场景。

## 3. 历史改动回放

```bash
.venv/bin/python -m benchmarks.repair_gate.history "$work/history" --trust-local
```

需要完整本地 Git 历史、可编辑开发环境、ripgrep 和飞书可选依赖。文本搜索、长行分页、空白匹配使用历史 Git 修正。模型目录缓存、飞书关停使用工作区修正。另导入一份留存的 Qwen3 4B 飞书改动。脚本会核对模型改动的旧版快照、新版快照和 Git 差异摘要。只执行挑选的模块与回归检查，不登录飞书或调用在线模型。已知修正用于检验工具，不统计为模型生成成绩。缺少历史 Git 对象会直接退出。

## 4. 失败才重试，还是每轮都对照

从 [PyPI 的 pytest-rerunfailures 16.7 版本页](https://pypi.org/project/pytest-rerunfailures/16.7/#files)获取原始通用 wheel，将路径设为 `PLUGIN_WHEEL`。脚本核对 SHA-256 后在独立进程中直接加载，无需将插件安装到当前环境。

```bash
.venv/bin/python -m benchmarks.repair_gate.compare "$work/paired" "$PLUGIN_WHEEL" --workers 2
```

P 表示通过，F 表示指定的故障触发。测试用可控计数器依次触发预设结果。八种新版序列分别运行普通 pytest、失败后最多重试两次、重试并启用 [--fail-on-flaky](https://pytest-rerunfailures.readthedocs.io/stable/cli.html)。各自的退出码和实际执行序列见 `plugin.json`。插件只测试新版，所以每个新版序列每种配置只跑一次，并按新版序列关联到 64 个配对里。

RinCode 运行八种旧版序列与八种新版序列的全部组合，单轮和三轮分别使用独立目录。单轮旧版复现后才测新版。多轮模式在旧版偶尔通过时仍继续采集对应的新版结果。若环境异常则提前停止。完整记录见 `pairs.csv`。三轮模式只有旧版 FFF、新版 PPP 才能进入评审。这种严格条件会增加测试成本，也可能让确实有效的偶发故障修正需要人工复查。

对照衡量判定逻辑。64 种组合来自人工穷举，不代表线上发生频率，不估算拦截率、生产收益、模型胜率或故障概率。一般持续集成脚本可以复刻同一套规则。RinCode 的额外价值包括检查变更范围、逐轮留证、记录人工决定和跨副本复验。

### 更接近的替代方案

从 [pytest-repeat 0.9.4](https://pypi.org/project/pytest-repeat/0.9.4/#files) 获取通用 wheel，把路径设为 `REPEAT_WHEEL`。使用上一步的 `pairs.csv` 运行以下对照，脚本会核对插件的 SHA-256。

```bash
.venv/bin/python -m benchmarks.repair_gate.repeat_control "$REPEAT_WHEEL" "$work/paired/pairs.csv" "$work/repeat"
```

对旧版和新版各八种预设顺序，分别实跑一次 `pytest --count=3`，将 16 次命令的观测按旧、新配成 64 组。只判断旧版命令非零且新版命令成功，7 组符合条件，其中 6 组旧版只在部分轮次失败。自写脚本进一步读取每一轮的结果，按和 RinCode 一致的规则分类，64 组结论相同。这里比较同一组判定条件，输入均为普通 pytest 函数，不据此比较进程隔离、性能或其他测试框架。见 `repeat.json`。

## 工程检查

运行 `make review-stress REVIEW_WORKERS=8 REVIEW_ROUNDS=100 REVIEW_VERIFY_RUNS=3` 可以检查多进程重复请求。100 轮并发操作各执行三组新旧测试，共应出现 600 次测试命令，100 次模拟生成，100 个有效决定。测试脚本在副本之外记录每一次实际启动的检查。断言同时检查每一轮的命令顺序、事件数、最终状态与原文件内容。测试使用本机进程、临时目录和固定生成器，不度量生产吞吐。
