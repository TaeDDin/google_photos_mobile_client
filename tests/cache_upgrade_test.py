import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

from gpmc.db import Storage
from gpmc.models import CollectionItem


class TestCacheWithUnusableAlbums(unittest.TestCase):
    """Albums missing from an old cache, or stored under a broken title, only come back with a full sync."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db_path = Path(folder.name) / "storage.db"

    def _make_cache(self, version, with_collections):
        with Storage(self.db_path) as storage:
            storage.update_sync_tokens("sync", "resume")
            storage.set_init_state(1)
            title = "{'8': 2037148013}"
            storage.update_collections([CollectionItem(collection_media_key="key", collection_album_id="", title=title, total_items=1, type=1, sort_order=0, is_custom_ordered=False)])
            storage.conn.execute("INSERT OR IGNORE INTO remote_media (media_key, file_name) VALUES ('gone', 'gone.mp4')")
            if not with_collections:
                storage.conn.execute("DROP TABLE collections")
            storage.conn.execute("UPDATE schema_version SET version = ?", (version,))
            storage.conn.commit()

    def test_is_synced_from_scratch_once(self):
        for version, with_collections in ((2, False), (3, False), (3, True)):
            with self.subTest(version=version, with_collections=with_collections):
                self._make_cache(version, with_collections)
                with Storage(self.db_path) as storage:
                    self.assertFalse(storage.get_init_state())
                    self.assertEqual(storage.get_sync_tokens(), ("", ""))
                    self.assertEqual(storage.conn.execute("SELECT COUNT(*) FROM collections").fetchone()[0], 0)
                    self.assertFalse(storage.filename_exists("gone.mp4"))
                    storage.update_sync_tokens("sync", "resume")
                    storage.set_init_state(1)
                with Storage(self.db_path) as storage:
                    self.assertTrue(storage.get_init_state())
                    self.assertEqual(storage.get_sync_tokens(), ("sync", "resume"))

    def test_first_schema_opened_by_many_at_once(self):
        def open_cache(path, barrier):
            barrier.wait()
            with Storage(path) as storage:
                return storage.get_init_state(), storage.get_sync_tokens()

        with ThreadPoolExecutor(8) as pool:
            for attempt in range(5):
                path = self.db_path.with_name(f"v1_{attempt}.db")
                conn = sqlite3.connect(path)
                conn.execute("CREATE TABLE state (id INTEGER PRIMARY KEY CHECK (id = 1), state_token TEXT, page_token TEXT, init_complete INTEGER)")
                conn.execute("INSERT INTO state VALUES (1, 'sync', 'resume', 1)")
                conn.commit()
                conn.close()
                barrier = Barrier(8)
                results = list(pool.map(lambda _: open_cache(path, barrier), range(8)))  # noqa: B023
                self.assertEqual(results, [(False, ("", ""))] * 8)


if __name__ == "__main__":
    unittest.main()
