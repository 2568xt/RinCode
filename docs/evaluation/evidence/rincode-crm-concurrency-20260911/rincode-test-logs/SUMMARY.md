# JdbcWtableStore.get 并发误删修复 — 证据与结论 (2026-09-11)

## 问题（TOCTOU）
`JdbcWtableStore.get()` 读到一条已过期记录后，调用 `deleteInConnection(...)` **仅按主键无条件删除**：

```
SELECT ... ; if (expires_at <= now) { DELETE ... WHERE space_type/table_id/row_key/col_key }
```

在 SELECT 与 DELETE 之间，另一个 JDBC 连接 B 可以用同一 key 写入有效新值；A 随后的按 key 删除会**误删 B 的新值**。

## 复现测试（确定性，无 sleep）
文件：`src/test/java/com/crm/ai/ainative/wtable/JdbcWtableStoreTest.java`

用 `java.lang.reflect.Proxy` 包一层 DataSource/Connection/PreparedStatement：
当读者 A 的 `DELETE` 语句执行前，回调通过**独立的 JDBC 连接**写入同 key 新值，然后才让 A 的删除真正执行。
交错完全由调用顺序决定（屏障语义），不依赖时间、不做 sleep 重试。

新增 3 个用例：
- `getDoesNotDeleteFreshValueWrittenByAnotherConnection`（新值**无 TTL**，`expires_at=NULL`）
- `getDoesNotDeleteFreshValueWithTtlWrittenByAnotherConnection`（新值**有 TTL**，未来过期）
- `getRemovesTrulyExpiredRecordAndReportsMiss`（**真正过期**仍返回 empty 且行被清理）

旧的 3 个用例保持不变。

## 最小生产修复
文件：`src/main/java/com/crm/ai/ainative/wtable/JdbcWtableStore.java`

1. `get()` 的过期清理由无条件 `deleteInConnection` 改为**条件删除** `deleteExpiredInConnection`
   （`... AND expires_at IS NOT NULL AND expires_at <= now`）：仅当该行在删除时**仍处于过期状态**才回收。
   并发写入的“有效新值”（无过期，或过期在未来）不会被删除。
2. 移除因此变为死代码的 `deleteInConnection` 私有方法。

未改动任何配置、POM、无关类或功能；未 reset / 未提交。

## 验证命令（默认 ~/.m2 + 默认 settings，离线，JAVA_HOME=Java21）
```
mvn -o -B -ntp -DskipTests=false -Dtest=JdbcWtableStoreTest test
```

## 结果
| 日志 | 内容 | 结果 |
|---|---|---|
| 01-baseline-existing-tests.log | 旧实现，仅原有 3 用例 | 3/3 PASS（基线） |
| 02-failing-regression-on-old-impl.log | **旧实现 + 新回归用例** | **2 ERRORS**（NoSuchElement：B 的新值被误删）→ 复现成功 |
| 03-passing-regression-on-fixed-impl.log | 修复后 | 6/6 PASS |
| 04-related-wtable-tests.log | JdbcWtableStoreTest + PresetSceneServiceTest | 9/9 PASS |
| 05-determinism-3x.log | 修复后连续跑 3 次 | 每次 6/6 PASS |

失败日志关键行：
```
getDoesNotDeleteFreshValueWrittenByAnotherConnection  <<< ERROR!
java.util.NoSuchElementException: No value present
  at ...assertFreshConcurrentWriteSurvives(JdbcWtableStoreTest.java:148)
```
（第 148 行即断言“B 的新值必须存活”，失败证明新值确被旧实现误删。）
