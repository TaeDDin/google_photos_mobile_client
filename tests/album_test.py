import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import MagicMock, patch

import requests

from gpmc.client import ALBUM_BATCH_SIZE, Client
from gpmc.db import Storage
from gpmc.models import CollectionItem


class TestAddToExistingAlbum(unittest.TestCase):
    def setUp(self):
        with patch("gpmc.client.Client._handle_auth_data", return_value="androidId=123&Email=test@gmail.com"):
            self.client = Client(auth_data="dummy")
        self.client.api = MagicMock()

    def test_batches_calls(self):
        """Media keys are split into api sized batches, all targeting the same album."""
        media_keys = [f"key_{i}" for i in range(ALBUM_BATCH_SIZE + 1)]

        album_key = self.client.add_to_existing_album(media_keys, "album_media_key")

        self.assertEqual(album_key, "album_media_key")
        self.assertEqual(self.client.api.add_media_to_album.call_count, 2)
        self.client.api.create_album.assert_not_called()

        first_call, second_call = self.client.api.add_media_to_album.call_args_list
        self.assertEqual(first_call.kwargs["album_media_key"], "album_media_key")
        self.assertEqual(len(first_call.kwargs["media_keys"]), ALBUM_BATCH_SIZE)
        self.assertEqual(len(second_call.kwargs["media_keys"]), 1)

    def test_empty_media_keys_is_a_noop(self):
        """An upload where every file failed must not hit the api."""
        album_key = self.client.add_to_existing_album([], "album_media_key")

        self.assertEqual(album_key, "album_media_key")
        self.client.api.add_media_to_album.assert_not_called()

    def test_album_name_and_album_id_are_mutually_exclusive(self):
        with self.assertRaises(ValueError):
            self.client.upload("some_path.jpg", album_name="TEST", album_id="album_media_key")


class TestAddToAlbum(unittest.TestCase):
    """`add_to_album` was refactored to share batching with `add_to_existing_album`."""

    def setUp(self):
        with patch("gpmc.client.Client._handle_auth_data", return_value="androidId=123&Email=test@gmail.com"):
            self.client = Client(auth_data="dummy")
        self.client.api = MagicMock()
        self.client.api.create_album.return_value = "new_album_key"

        cache_dir = tempfile.TemporaryDirectory()
        self.addCleanup(cache_dir.cleanup)
        self.client.cache_dir = Path(cache_dir.name)
        self.client.db_path = self.client.cache_dir / "storage.db"
        self.client.update_cache = MagicMock()

    def test_creates_album_with_first_batch_then_appends(self):
        media_keys = [f"key_{i}" for i in range(ALBUM_BATCH_SIZE + 10)]

        album_keys = self.client.add_to_album(media_keys, "TEST", show_progress=False)

        self.assertEqual(album_keys, ["new_album_key"])
        self.client.api.create_album.assert_called_once()
        self.assertEqual(len(self.client.api.create_album.call_args.kwargs["media_keys"]), ALBUM_BATCH_SIZE)

        self.client.api.add_media_to_album.assert_called_once()
        self.assertEqual(self.client.api.add_media_to_album.call_args.kwargs["album_media_key"], "new_album_key")
        self.assertEqual(len(self.client.api.add_media_to_album.call_args.kwargs["media_keys"]), 10)

    def test_single_batch_makes_no_append_call(self):
        album_keys = self.client.add_to_album(["key_0"], "TEST", show_progress=False)

        self.assertEqual(album_keys, ["new_album_key"])
        self.client.api.create_album.assert_called_once()
        self.client.api.add_media_to_album.assert_not_called()

    def _cache_old_album(self, **_kwargs):
        with Storage(self.client.db_path) as storage:
            storage.update_collections(
                [CollectionItem(collection_media_key="old_album_key", collection_album_id="id", title="TEST", total_items=1, type=1, sort_order=0, is_custom_ordered=False)]
            )

    def test_reuses_an_album_with_the_same_name(self):
        self.client.update_cache.side_effect = self._cache_old_album
        media_keys = [f"key_{i}" for i in range(ALBUM_BATCH_SIZE + 1)]

        album_keys = self.client.add_to_album(media_keys, "TEST", show_progress=False)

        self.assertEqual(album_keys, ["old_album_key"])
        self.client.api.create_album.assert_not_called()
        calls = self.client.api.add_media_to_album.call_args_list
        self.assertEqual([call.kwargs["album_media_key"] for call in calls], ["old_album_key"] * 2)
        self.assertEqual([key for call in calls for key in call.kwargs["media_keys"]], media_keys)

    def test_uploads_at_once_share_a_new_album(self):
        with patch("gpmc.client.Client._handle_auth_data", return_value="androidId=123&Email=test@gmail.com"):
            clients = [Client(auth_data="dummy") for _ in range(4)]
        created = []

        def create_album(**_kwargs):
            time.sleep(0.05)
            created.append(f"album_{len(created)}")
            return created[-1]

        for client in clients:
            client.api = MagicMock()
            client.api.create_album.side_effect = create_album
            client.cache_dir = self.client.cache_dir
            client.db_path = self.client.db_path
            client.update_cache = MagicMock()

        with ThreadPoolExecutor(len(clients)) as pool:
            results = list(pool.map(lambda client: client.add_to_album(["key"], "TEST", show_progress=False), clients))

        self.assertEqual(created, ["album_0"])
        self.assertEqual(results, [["album_0"]] * len(clients))

    def test_nothing_uploaded_does_not_sync(self):
        self.assertEqual(self.client.add_to_album([], "TEST", show_progress=False), [])
        self.client.update_cache.assert_not_called()

    def _refuse_additions(self, status):
        response = requests.Response()
        response.status_code = status
        self.client.api.add_media_to_album.side_effect = requests.HTTPError(response=response)

    def test_replaces_an_album_that_is_gone(self):
        self._cache_old_album()
        self._refuse_additions(404)

        self.assertEqual(self.client.add_to_album(["key_0"], "TEST", show_progress=False), ["new_album_key"])
        self.assertEqual(self.client.api.create_album.call_args.kwargs["media_keys"], ["key_0"])

        self.client.api.add_media_to_album.side_effect = None
        self.assertEqual(self.client.add_to_album(["key_1"], "TEST", show_progress=False), ["new_album_key"])
        self.client.api.create_album.assert_called_once()

    def test_keeps_an_album_after_an_unrelated_refusal(self):
        self._cache_old_album()
        self._refuse_additions(401)

        with self.assertRaises(requests.HTTPError):
            self.client.add_to_album(["key_0"], "TEST", show_progress=False)
        self.client.api.create_album.assert_not_called()

    def test_finishes_when_a_new_album_cannot_be_cached(self):
        media_keys = [f"key_{i}" for i in range(ALBUM_BATCH_SIZE + 1)]
        with patch.object(Storage, "update_collections", side_effect=sqlite3.OperationalError("database is locked")):
            self.assertEqual(self.client.add_to_album(media_keys, "TEST", show_progress=False), ["new_album_key"])
        self.client.api.add_media_to_album.assert_called_once()

    def test_goes_on_without_a_usable_lock(self):
        lock = self.client.cache_dir / "album_lock.db"
        lock.write_bytes(b"not a database" * 100)
        self.assertEqual(self.client.add_to_album(["key"], "damaged", show_progress=False), ["new_album_key"])
        lock.unlink()
        lock.mkdir()
        self.assertEqual(self.client.add_to_album(["key"], "unopenable", show_progress=False), ["new_album_key"])

    def test_waits_for_another_process(self):
        script = f"""
import sqlite3
lock = sqlite3.connect({str(self.client.cache_dir / "album_lock.db")!r}, isolation_level=None)
lock.execute("BEGIN IMMEDIATE")
print("locked", flush=True)
input()
"""
        with subprocess.Popen([sys.executable, "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as holder, ThreadPoolExecutor(1) as pool:
            self.assertEqual(holder.stdout.readline().strip(), "locked")
            upload = pool.submit(self.client.add_to_album, ["key"], "TEST", show_progress=False)
            time.sleep(0.5)
            waited = not upload.done()
            holder.communicate("\n")
            self.assertEqual(upload.result(timeout=10), ["new_album_key"])
        self.assertTrue(waited)


if __name__ == "__main__":
    unittest.main()
