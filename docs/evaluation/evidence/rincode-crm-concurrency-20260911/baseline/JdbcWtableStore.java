package com.crm.ai.ainative.wtable;

import org.springframework.util.StringUtils;

import javax.sql.DataSource;
import java.nio.charset.StandardCharsets;
import java.sql.Connection;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Statement;
import java.util.ArrayList;
import java.util.List;
import java.util.Optional;
import java.util.regex.Pattern;

/**
 * MySQL-compatible JDBC implementation of the application's WTABLE subset.
 *
 * <p>The table deliberately stores both spaces in one durable table.  The
 * {@code space_type} column is part of the primary key, so a default-space
 * value and a Z-space value with the same logical key never overwrite one
 * another.  Scans use a keyset cursor ({@code score,col_key} or
 * {@code col_key}) instead of OFFSET, which keeps pagination stable when rows
 * have equal scores.</p>
 */
public class JdbcWtableStore implements WtableStore {

    public static final String DEFAULT_TABLE_NAME = "t_agent_paw_wtable";
    private static final int MAX_KEY_BYTES = 512;
    private static final Pattern IDENTIFIER = Pattern.compile("[A-Za-z0-9_]+");

    private final DataSource dataSource;
    private final String tableName;
    private volatile boolean initialized;

    public JdbcWtableStore(DataSource dataSource) {
        this(dataSource, DEFAULT_TABLE_NAME);
    }

    public JdbcWtableStore(DataSource dataSource, String tableName) {
        if (dataSource == null) {
            throw new IllegalArgumentException("dataSource 不能为空");
        }
        if (!StringUtils.hasText(tableName) || !IDENTIFIER.matcher(tableName).matches()) {
            throw new IllegalArgumentException("非法 WTABLE 表名");
        }
        this.dataSource = dataSource;
        this.tableName = tableName;
    }

    @Override
    public void initialize() throws WtableException {
        if (initialized) {
            return;
        }
        synchronized (this) {
            if (initialized) {
                return;
            }
            String sql = "CREATE TABLE IF NOT EXISTS `" + tableName + "` ("
                    + "`space_type` TINYINT NOT NULL,"
                    + "`table_id` INT NOT NULL,"
                    + "`row_key` VARBINARY(512) NOT NULL,"
                    + "`col_key` VARBINARY(512) NOT NULL,"
                    + "`value_data` BLOB NULL,"
                    + "`score` BIGINT NOT NULL DEFAULT 0,"
                    + "`expires_at` BIGINT NULL,"
                    + "PRIMARY KEY (`space_type`,`table_id`,`row_key`,`col_key`)"
                    + ")";
            try (Connection connection = dataSource.getConnection();
                 Statement statement = connection.createStatement()) {
                statement.execute(sql);
                initialized = true;
            } catch (SQLException e) {
                throw failure("初始化 WTABLE schema 失败", e);
            }
        }
    }

    @Override
    public void set(int tableId, byte[] rowKey, byte[] colKey, byte[] value, long score,
                    boolean zSpace, int ttlSeconds) throws WtableException {
        initialize();
        validateKey(rowKey, "rowKey");
        validateKey(colKey, "colKey");
        byte[] safeValue = value == null ? new byte[0] : value.clone();
        long expiresAt = expiryFromTtl(ttlSeconds);
        String updateSql = "UPDATE `" + tableName + "` SET `value_data`=?,`score`=?,`expires_at`=?"
                + " WHERE `space_type`=? AND `table_id`=? AND `row_key`=? AND `col_key`=?";
        String insertSql = "INSERT INTO `" + tableName + "`"
                + " (`space_type`,`table_id`,`row_key`,`col_key`,`value_data`,`score`,`expires_at`)"
                + " VALUES (?,?,?,?,?,?,?)";
        try (Connection connection = dataSource.getConnection()) {
            int updated;
            try (PreparedStatement statement = connection.prepareStatement(updateSql)) {
                bindValue(statement, safeValue, score, expiresAt, zSpace, tableId, rowKey, colKey);
                updated = statement.executeUpdate();
            }
            if (updated == 0) {
                try (PreparedStatement statement = connection.prepareStatement(insertSql)) {
                    bindInsert(statement, zSpace, tableId, rowKey, colKey, safeValue, score, expiresAt);
                    statement.executeUpdate();
                } catch (SQLException insertFailure) {
                    // Another node may have inserted the key between UPDATE and
                    // INSERT.  Retrying UPDATE makes this an idempotent upsert.
                    try (PreparedStatement statement = connection.prepareStatement(updateSql)) {
                        bindValue(statement, safeValue, score, expiresAt, zSpace, tableId, rowKey, colKey);
                        if (statement.executeUpdate() == 0) {
                            throw insertFailure;
                        }
                    }
                }
            }
        } catch (SQLException e) {
            throw failure("写入 WTABLE 失败", e);
        }
    }

    @Override
    public Optional<Entry> get(int tableId, byte[] rowKey, byte[] colKey, boolean zSpace)
            throws WtableException {
        initialize();
        validateKey(rowKey, "rowKey");
        validateKey(colKey, "colKey");
        String sql = "SELECT `value_data`,`score`,`expires_at` FROM `" + tableName + "`"
                + " WHERE `space_type`=? AND `table_id`=? AND `row_key`=? AND `col_key`=?";
        try (Connection connection = dataSource.getConnection();
             PreparedStatement statement = connection.prepareStatement(sql)) {
            bindKey(statement, zSpace, tableId, rowKey, colKey);
            try (ResultSet result = statement.executeQuery()) {
                if (!result.next()) {
                    return Optional.empty();
                }
                long expiresAt = result.getLong(3);
                if (!result.wasNull() && expiresAt <= System.currentTimeMillis()) {
                    deleteInConnection(connection, zSpace, tableId, rowKey, colKey);
                    return Optional.empty();
                }
                return Optional.of(new Entry(result.getBytes(1), result.getLong(2)));
            }
        } catch (SQLException e) {
            throw failure("读取 WTABLE 失败", e);
        }
    }

    @Override
    public void delete(int tableId, byte[] rowKey, byte[] colKey, boolean zSpace)
            throws WtableException {
        initialize();
        validateKey(rowKey, "rowKey");
        validateKey(colKey, "colKey");
        String sql = "DELETE FROM `" + tableName + "`"
                + " WHERE `space_type`=? AND `table_id`=? AND `row_key`=? AND `col_key`=?";
        try (Connection connection = dataSource.getConnection();
             PreparedStatement statement = connection.prepareStatement(sql)) {
            bindKey(statement, zSpace, tableId, rowKey, colKey);
            statement.executeUpdate();
        } catch (SQLException e) {
            throw failure("删除 WTABLE 记录失败", e);
        }
    }

    @Override
    public long increment(int tableId, byte[] rowKey, byte[] colKey, long delta, boolean zSpace)
            throws WtableException {
        initialize();
        validateKey(rowKey, "rowKey");
        validateKey(colKey, "colKey");
        String updateSql = "UPDATE `" + tableName + "` SET `score`=`score`+?"
                + " WHERE `space_type`=? AND `table_id`=? AND `row_key`=? AND `col_key`=?"
                + " AND (`expires_at` IS NULL OR `expires_at`>?)";
        String insertSql = "INSERT INTO `" + tableName + "`"
                + " (`space_type`,`table_id`,`row_key`,`col_key`,`value_data`,`score`,`expires_at`)"
                + " VALUES (?,?,?,?,?,?,NULL)";
        String scoreSql = "SELECT `score` FROM `" + tableName + "`"
                + " WHERE `space_type`=? AND `table_id`=? AND `row_key`=? AND `col_key`=?";
        SQLException lastFailure = null;
        for (int attempt = 0; attempt < 3; attempt++) {
            try (Connection connection = dataSource.getConnection()) {
                try (PreparedStatement statement = connection.prepareStatement(updateSql)) {
                    statement.setLong(1, delta);
                    bindKey(statement, 2, zSpace, tableId, rowKey, colKey);
                    statement.setLong(6, System.currentTimeMillis());
                    if (statement.executeUpdate() > 0) {
                        try (PreparedStatement scoreStatement = connection.prepareStatement(scoreSql)) {
                            bindKey(scoreStatement, zSpace, tableId, rowKey, colKey);
                            try (ResultSet result = scoreStatement.executeQuery()) {
                                if (result.next()) {
                                    return result.getLong(1);
                                }
                            }
                        }
                    }
                }
                try (PreparedStatement statement = connection.prepareStatement(insertSql)) {
                    statement.setInt(1, zSpace ? 1 : 0);
                    statement.setInt(2, tableId);
                    statement.setBytes(3, rowKey);
                    statement.setBytes(4, colKey);
                    statement.setBytes(5, Long.toString(delta).getBytes(StandardCharsets.UTF_8));
                    statement.setLong(6, delta);
                    statement.executeUpdate();
                    return delta;
                } catch (SQLException insertFailure) {
                    lastFailure = insertFailure;
                    // A stale expired row can retain the primary key.  Remove
                    // only that expired key before retrying the atomic update.
                    deleteExpiredInConnection(connection, zSpace, tableId, rowKey, colKey);
                }
            } catch (SQLException e) {
                lastFailure = e;
            }
        }
        throw failure("递增 WTABLE 计数失败", lastFailure);
    }

    @Override
    public int expire(int tableId, byte[] rowKey, byte[] colKey, int ttlSeconds, boolean zSpace)
            throws WtableException {
        initialize();
        validateKey(rowKey, "rowKey");
        validateKey(colKey, "colKey");
        String sql = "UPDATE `" + tableName + "` SET `expires_at`=?"
                + " WHERE `space_type`=? AND `table_id`=? AND `row_key`=? AND `col_key`=?"
                + " AND (`expires_at` IS NULL OR `expires_at`>?)";
        long expiresAt = expiryFromTtl(ttlSeconds);
        try (Connection connection = dataSource.getConnection();
             PreparedStatement statement = connection.prepareStatement(sql)) {
            if (expiresAt <= 0) {
                statement.setNull(1, java.sql.Types.BIGINT);
            } else {
                statement.setLong(1, expiresAt);
            }
            bindKey(statement, 2, zSpace, tableId, rowKey, colKey);
            statement.setLong(6, System.currentTimeMillis());
            return statement.executeUpdate();
        } catch (SQLException e) {
            throw failure("设置 WTABLE 过期时间失败", e);
        }
    }

    @Override
    public Page scan(int tableId, byte[] rowKey, boolean zSpace, boolean ascending,
                     boolean orderByScore, int limit, ScanReply.Cursor cursor)
            throws WtableException {
        initialize();
        validateKey(rowKey, "rowKey");
        int safeLimit = Math.max(1, Math.min(limit, 10_000));
        StringBuilder sql = new StringBuilder("SELECT `col_key`,`value_data`,`score` FROM `")
                .append(tableName).append("` WHERE `space_type`=? AND `table_id`=? AND `row_key`=?")
                .append(" AND (`expires_at` IS NULL OR `expires_at`>?)");
        if (cursor != null) {
            if (orderByScore) {
                sql.append(ascending
                        ? " AND (`score`>? OR (`score`=? AND `col_key`>?))"
                        : " AND (`score`<? OR (`score`=? AND `col_key`<?))");
            } else {
                sql.append(ascending ? " AND `col_key`>?" : " AND `col_key`<?");
            }
        }
        if (orderByScore) {
            sql.append(" ORDER BY `score` ").append(ascending ? "ASC" : "DESC")
                    .append(",`col_key` ").append(ascending ? "ASC" : "DESC");
        } else {
            sql.append(" ORDER BY `col_key` ").append(ascending ? "ASC" : "DESC");
        }
        sql.append(" LIMIT ?");

        // Always fetch one look-ahead row.  A page of exactly 10,000 rows may
        // still have a successor, so treating that size as the end would make
        // the last page silently truncate a scan.
        int queryLimit = safeLimit + 1;
        List<ScanKV> items = new ArrayList<>(queryLimit);
        try (Connection connection = dataSource.getConnection();
             PreparedStatement statement = connection.prepareStatement(sql.toString())) {
            int index = 1;
            statement.setInt(index++, zSpace ? 1 : 0);
            statement.setInt(index++, tableId);
            statement.setBytes(index++, rowKey);
            statement.setLong(index++, System.currentTimeMillis());
            if (cursor != null) {
                if (orderByScore) {
                    statement.setLong(index++, cursor.score());
                    statement.setLong(index++, cursor.score());
                    statement.setBytes(index++, cursor.colKey());
                } else {
                    statement.setBytes(index++, cursor.colKey());
                }
            }
            statement.setInt(index, queryLimit);
            try (ResultSet result = statement.executeQuery()) {
                while (result.next()) {
                    items.add(new ScanKV(result.getBytes(1), result.getBytes(2), result.getLong(3)));
                }
            }
        } catch (SQLException e) {
            throw failure("扫描 WTABLE 失败", e);
        }
        boolean end = items.size() <= safeLimit;
        if (!end) {
            items = new ArrayList<>(items.subList(0, safeLimit));
        }
        ScanReply.Cursor nextCursor = items.isEmpty() ? cursor : new ScanReply.Cursor(
                items.get(items.size() - 1).getColKey(), items.get(items.size() - 1).getScore());
        return new Page(items, end, nextCursor);
    }

    private void bindValue(PreparedStatement statement, byte[] value, long score, long expiresAt,
                           boolean zSpace, int tableId, byte[] rowKey, byte[] colKey) throws SQLException {
        statement.setBytes(1, value);
        statement.setLong(2, score);
        if (expiresAt <= 0) {
            statement.setNull(3, java.sql.Types.BIGINT);
        } else {
            statement.setLong(3, expiresAt);
        }
        bindKey(statement, 4, zSpace, tableId, rowKey, colKey);
    }

    private void bindInsert(PreparedStatement statement, boolean zSpace, int tableId, byte[] rowKey,
                            byte[] colKey, byte[] value, long score, long expiresAt) throws SQLException {
        statement.setInt(1, zSpace ? 1 : 0);
        statement.setInt(2, tableId);
        statement.setBytes(3, rowKey);
        statement.setBytes(4, colKey);
        statement.setBytes(5, value);
        statement.setLong(6, score);
        if (expiresAt <= 0) {
            statement.setNull(7, java.sql.Types.BIGINT);
        } else {
            statement.setLong(7, expiresAt);
        }
    }

    private void bindKey(PreparedStatement statement, boolean zSpace, int tableId,
                         byte[] rowKey, byte[] colKey) throws SQLException {
        bindKey(statement, 1, zSpace, tableId, rowKey, colKey);
    }

    private void bindKey(PreparedStatement statement, int start, boolean zSpace, int tableId,
                         byte[] rowKey, byte[] colKey) throws SQLException {
        statement.setInt(start, zSpace ? 1 : 0);
        statement.setInt(start + 1, tableId);
        statement.setBytes(start + 2, rowKey);
        statement.setBytes(start + 3, colKey);
    }

    private void deleteInConnection(Connection connection, boolean zSpace, int tableId,
                                    byte[] rowKey, byte[] colKey) throws SQLException {
        String sql = "DELETE FROM `" + tableName + "` WHERE `space_type`=? AND `table_id`=?"
                + " AND `row_key`=? AND `col_key`=?";
        try (PreparedStatement statement = connection.prepareStatement(sql)) {
            bindKey(statement, zSpace, tableId, rowKey, colKey);
            statement.executeUpdate();
        }
    }

    private void deleteExpiredInConnection(Connection connection, boolean zSpace, int tableId,
                                           byte[] rowKey, byte[] colKey) throws SQLException {
        String sql = "DELETE FROM `" + tableName + "` WHERE `space_type`=? AND `table_id`=?"
                + " AND `row_key`=? AND `col_key`=? AND `expires_at` IS NOT NULL AND `expires_at`<=?";
        try (PreparedStatement statement = connection.prepareStatement(sql)) {
            bindKey(statement, zSpace, tableId, rowKey, colKey);
            statement.setLong(5, System.currentTimeMillis());
            statement.executeUpdate();
        }
    }

    private static long expiryFromTtl(int ttlSeconds) {
        if (ttlSeconds <= 0) {
            return 0L;
        }
        long now = System.currentTimeMillis();
        long seconds = ttlSeconds;
        long millis = seconds > Long.MAX_VALUE / 1000L ? Long.MAX_VALUE : seconds * 1000L;
        return now > Long.MAX_VALUE - millis ? Long.MAX_VALUE : now + millis;
    }

    private static void validateKey(byte[] key, String name) throws WtableException {
        if (key == null) {
            throw new WtableException(name + " 不能为空");
        }
        if (key.length > MAX_KEY_BYTES) {
            throw new WtableException(name + " 长度超过 " + MAX_KEY_BYTES + " 字节");
        }
    }

    private static WtableException failure(String message, SQLException cause) {
        return new WtableException(message + (cause == null ? "" : ": " + cause.getMessage()), cause);
    }
}
