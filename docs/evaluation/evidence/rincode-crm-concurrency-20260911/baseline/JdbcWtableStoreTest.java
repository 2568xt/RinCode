package com.crm.ai.ainative.wtable;

import com.crm.ai.ainative.utils.WtableClientHelper;
import org.h2.jdbcx.JdbcDataSource;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

class JdbcWtableStoreTest {

    private WtableClientHelper helper;

    @BeforeEach
    void setUp() {
        JdbcDataSource dataSource = new JdbcDataSource();
        dataSource.setURL("jdbc:h2:mem:wtable_" + System.nanoTime() + ";MODE=MySQL;DB_CLOSE_DELAY=-1");
        helper = new WtableClientHelper(new JdbcWtableStore(dataSource));
    }

    @Test
    void separatesSpacesAndPaginatesDefaultKeysInByteOrder() throws Exception {
        helper.set(3, "row", "b", "default-b");
        helper.set(3, "row", "a", "default-a");
        helper.zSet(3, "row", "a", "z-a", 10);

        assertEquals("default-a", helper.getString(3, "row", "a").orElseThrow());
        assertEquals("z-a", helper.zGetString(3, "row", "a").orElseThrow());

        ScanReply first = helper.scan(3, "row", true, 1);
        assertEquals(List.of("a"), columns(first));
        assertFalse(first.isEnd());
        ScanReply second = helper.scanMore(first);
        assertEquals(List.of("b"), columns(second));
        assertTrue(second.isEnd());
    }

    @Test
    void ordersZSpaceByScoreThenColumnAndContinuesWithStableCursor() throws Exception {
        helper.zSet(4, "row", "c", "c", 10);
        helper.zSet(4, "row", "a", "a", 20);
        helper.zSet(4, "row", "b", "b", 20);

        ScanReply first = helper.zScan(4, "row", false, true, 2);
        assertEquals(List.of("b", "a"), columns(first));
        assertFalse(first.isEnd());
        ScanReply second = helper.scanMore(first);
        assertEquals(List.of("c"), columns(second));
        assertTrue(second.isEnd());
    }

    @Test
    void incrementsAtomicallyAcrossConcurrentJdbcConnections() throws Exception {
        int workers = 6;
        int incrementsPerWorker = 25;
        ExecutorService executor = Executors.newFixedThreadPool(workers);
        CountDownLatch start = new CountDownLatch(1);
        List<java.util.concurrent.Future<?>> futures = new ArrayList<>();
        for (int i = 0; i < workers; i++) {
            futures.add(executor.submit(() -> {
                start.await();
                for (int n = 0; n < incrementsPerWorker; n++) {
                    helper.zIncr(5, "row", "counter", 1);
                }
                return null;
            }));
        }
        start.countDown();
        for (var future : futures) {
            future.get(10, TimeUnit.SECONDS);
        }
        executor.shutdownNow();
        assertEquals(workers * incrementsPerWorker,
                helper.zGet(5, "row", "counter").orElseThrow().getScore());
    }

    private static List<String> columns(ScanReply reply) {
        return reply.getKvs().stream()
                .map(item -> new String(item.getColKey(), StandardCharsets.UTF_8))
                .toList();
    }
}
