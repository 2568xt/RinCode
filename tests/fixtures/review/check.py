"""Four I/O regressions for the projected catalog, driven by run_case.py."""

import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from rincode.call_efficiency import model_catalog_cache


class CatalogCase(unittest.TestCase):
    def setUp(self):
        target = Path(__file__).parent / "rincode/call_efficiency/model_catalog_cache.py"
        self.assertEqual(Path(model_catalog_cache.__file__).resolve(), target.resolve())
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "model-catalog.json"
        self.cache = model_catalog_cache
        restore = patch.object(self.cache, "_CACHE_PATH", self.path)
        restore.start()
        self.addCleanup(restore.stop)

    def test_roundtrip(self):
        models = {"demo": {"context_length": 4096}}
        self.cache.save(models)
        stored, timestamp = self.cache.load()
        self.assertEqual(stored, models)
        self.assertGreater(timestamp, 0)

    def test_invalid_envelope_is_a_cache_miss(self):
        self.path.write_text("[]", encoding="utf-8")
        self.assertIsNone(self.cache.load())

    def test_threaded_writers_publish_two_complete_snapshots(self):
        # Synchronize two writers *after* serialization, immediately before
        # atomic rename. Neither writer is allowed to publish another's file.
        barrier = threading.Barrier(2, timeout=5)
        real_replace = os.replace
        published = []

        def synchronized_replace(source, target):
            barrier.wait()
            real_replace(source, target)
            published.append(Path(source).name)

        snapshots = [{"a": {"context_length": 4096}}, {"b": {"context_length": 8192}}]
        with patch.object(os, "replace", synchronized_replace):
            with ThreadPoolExecutor(max_workers=2) as pool:
                list(pool.map(self.cache.save, snapshots))
        self.assertEqual(len(set(published)), 2, published)
        self.assertIn(self.cache.load()[0], snapshots)
        self.assertEqual(list(self.path.parent.glob("*.tmp")), [])

    def test_rename_error_keeps_previous_cache_and_cleans_scratch(self):
        previous = {"old": {"context_length": 1024}}
        self.cache.save(previous)
        with patch.object(os, "replace", side_effect=OSError("injected rename failure")):
            self.cache.save({"new": {"context_length": 4096}})
        self.assertEqual(self.cache.load()[0], previous)
        self.assertEqual(list(self.path.parent.glob("*.tmp")), [])
