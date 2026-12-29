import tempfile
import unittest
from pathlib import Path

from gpmc.db import Storage


class TestCacheWithoutCollections(unittest.TestCase):
    """A cache that never stored albums must be synced from scratch, or its existing albums are never found."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db_path = Path(folder.name) / "storage.db"
        with Storage(self.db_path) as storage:
            storage.update_sync_tokens("sync", "resume")
            storage.set_init_state(1)

    def _drop_collections(self, version):
        with Storage(self.db_path) as storage:
            storage.conn.execute("DROP TABLE collections")
            storage.conn.execute("UPDATE schema_version SET version = ?", (version,))
            storage.conn.commit()

    def test_is_synced_from_scratch_once(self):
        for version in (2, 3):
            with self.subTest(version=version):
                self._drop_collections(version)
                with Storage(self.db_path) as storage:
                    self.assertFalse(storage.get_init_state())
                    self.assertEqual(storage.get_sync_tokens(), ("", ""))
                    storage.update_sync_tokens("sync", "resume")
                    storage.set_init_state(1)
                with Storage(self.db_path) as storage:
                    self.assertTrue(storage.get_init_state())
                    self.assertEqual(storage.get_sync_tokens(), ("sync", "resume"))


if __name__ == "__main__":
    unittest.main()
