# RinCode 修复 CRM AI 并发误删：一次可复核的实测

日期：2026-09-11（Asia/Shanghai）。目标是 CRM AI 后端当前工作区，路径为 `/Users/yuanzilin/Downloads/CRMAI/crm_agent_paw`。本次针对应用并发逻辑审计，不是依赖 CVE 扫描，也不代表全项目没有其他漏洞。

## 为什么选这个问题

`JdbcWtableStore.get()` 先读取记录的 `expires_at`，发现过期后调用只按主键删除的清理方法。这两个数据库操作之间存在窗口：

1. 连接 A 读取到已过期旧值。
2. 连接 B 对相同 key 写入有效新值，并提交。
3. A 继续清理，按 key 删除了 B 刚写的新值。

即便使用线程安全连接池、即便单条 SQL 是原子的，跨语句的检查与删除也不能自动成为原子操作。影响是有效数据丢失；这里没有证明越权、远程代码执行或生产环境受攻击。

## 扫描中其他仍待处理的风险

下面三项来自当前源码与可成立的交错分析，尚未新增复现测试，本轮没有修复：

| 位置 | 交错与影响 | 后续验收建议 |
|---|---|---|
| `SessionAgentManager.java:84–98` | 同 key 两线程 miss 后各自构建；`putIfAbsent` 的输家返回赢家实例，但自己创建的实例没有 close，可能泄漏资源。淘汰监听器覆盖不到未进入缓存的对象。 | 用屏障制造同时构建，验证未采用对象释放、缓存对象不提前关闭。 |
| `SessionAgentManager.java:93–94,112–134` | 构建旧配置期间发生失效，失效完成后构建结果才回填缓存，后续仍复用旧配置。 | 覆盖两个 evictAgent 重载和 clearAll 的构建中失效；验证不回填旧配置。 |
| `AgentService.java:433–444,474–481` | 旧状态进入异步压缩，新请求已写入新消息，压缩完成后无条件保存旧状态衍生结果，可能覆盖新消息。 | 暂停压缩结果、插入新轮次写入、验证存储版本或条件写能拒绝旧结果。 |

`InFlightSessionRegistry` 已有独立注册句柄和 compare-remove，本轮没有把已修复的“旧流清掉新流注册”重新列为漏洞。它解决的是注册生命周期，不能据此推导会话状态存储已经具备跨节点一致性。

## 如何交给 RinCode

审计者给出问题位置、交错序列和验收条件，未预先修改生产实现。要求 RinCode 使用真实 H2 JDBC，借助屏障或代理稳定控制交错；旧实现先失败，之后最小修改并让测试通过。场景包括有效新值有 TTL、无 TTL，以及真正过期仍返回 empty。原始提示保存在证据目录 `prompt.txt`。

桌面版可读取画面，但本次自动化输入没有生效，目录选择也未完成，并报过 `noWindowsAvailable`。因此最终采用真实 RinCode CLI，命令入口为 `rincode run`，会话为 `cli:crm-concurrency-20260911`。后续截图是浏览器中的**真实 CLI 日志观察页**，不是 RinCode 原生桌面修复画面。

第一次运行按早期项目文档使用 `/tmp/crmai-p0-m2` 和公开 settings，进入依赖准备等待。审计者独立确认默认缓存下 `mvn -o -B -ntp -DskipTests=false -Dtest=JdbcWtableStoreTest test` 可在约 6 秒通过原有 3 个测试，于是中止等待并提供一次环境纠正提示。不能把本次结果描述成零干预或桌面端完整成功。

## 结果与独立验收

**结论：RinCode 成功完成了本轮选定的并发误删修复。** 实际调用模型为 `deepseek/deepseek-v4-flash`，有一次环境纠正提示；生产修复和新增测试由 RinCode 完成，审计者未代写补丁。

生产改动复用已有 `deleteExpiredInConnection`：删除语句在数据库内同时检查 key 和 `expires_at IS NOT NULL AND expires_at <= now`，因此仍然有效的新值不满足删除条件。移除因本次修改变为未使用的旧删除方法。

新增测试用 JDBC 动态代理在 A 执行 DELETE 前，通过另一个真实 H2 连接完成 B 的写入。回调运行在同一 Java 线程，但数据库操作来自不同连接，确定性构造真实竞态的危险交错；它不是并发压测，也没有依赖 sleep。

| 验证 | 结果 |
|---|---|
| 原有基线 | 3/3 通过 |
| RinCode：旧实现 + 新测试 | 6 个测试，2 个错误，均为读取新值时 `NoSuchElementException` |
| RinCode：修复后测试 | 6/6 通过 |
| RinCode：相关回归 | 9/9 通过；另有三次 6/6 复跑 |
| 审计者：隔离副本恢复冻结旧源码，保留新测试，Java 21 | 6 个测试，重现相同 2 个错误 |
| 审计者：当前修复源码，Java 21，相关回归 | 9/9 通过，0 failures/errors/skips |

本次源码散列核对：`src`、`p0-core` 范围内仅 `JdbcWtableStore.java` 和 `JdbcWtableStoreTest.java` 变化，没有新增源码文件。它们在运行前就属于 untracked 文件，因此交付使用工作区基线生成的 [修复补丁](evidence/rincode-crm-concurrency-20260911/rincode-fix.patch)，不能只靠 `git diff` 判断是否修改。RinCode 首次运行另生成了工作区记忆和会话运行资料，未将它们当作业务代码成果。

公开 Maven 依赖现在可以构建本项目；本轮完整编译了主源码，但测试范围仅是上述 9 个用例。没有运行全部 Spring 应用集成测试或真实 MySQL、Redis、多副本环境。H2 验证不能外推为生产数据库压测或全项目一致性认证。

复核命令（在 CRM AI 后端目录，设置本机 Java 21 的 JAVA_HOME）：

```sh
mvn -o -B -ntp -DskipTests=false \
  -Dtest=JdbcWtableStoreTest,PresetSceneServiceTest test
```

[独立旧实现失败日志](evidence/rincode-crm-concurrency-20260911/independent-original-with-new-tests.log) · [独立修复后成功日志](evidence/rincode-crm-concurrency-20260911/independent-fixed-related-tests.log) · [RinCode 完整运行输出](evidence/rincode-crm-concurrency-20260911/rincode-run.log) · [初始提示](evidence/rincode-crm-concurrency-20260911/prompt.txt) · [环境纠正提示](evidence/rincode-crm-concurrency-20260911/environment-followup.txt)

## 截图记录

按实际阶段间隔截屏，不是视频，也不是事后生成的虚构运行画面。01 为 RinCode 桌面；02–07 为运行期间的 CLI 日志观察页；09 为真实验收日志汇总页。狭窄视口的过程截图仅展示可见部分，完整文本以日志为准。

![RinCode 桌面初始状态](evidence/rincode-crm-concurrency-20260911/01-desktop-before.png)

![RinCode 分析阶段](evidence/rincode-crm-concurrency-20260911/02-rincode-analysis.png)

![旧实现复现与修复](evidence/rincode-crm-concurrency-20260911/05-reproduced-and-fixed.png)

![独立验证汇总](evidence/rincode-crm-concurrency-20260911/09-verification-summary.png)

## 证据说明

原始日志、提示、源码基线散列、截图与独立测试结果位于本篇对应证据目录。仓库开始时已有大量未提交改动，比较基于运行前工作区快照，不把历史改动计入 RinCode 成果。未执行生产部署，也未触发企业服务操作。
