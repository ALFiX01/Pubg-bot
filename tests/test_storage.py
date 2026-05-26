import json
import os
import time
import unittest
from contextlib import suppress
from pathlib import Path

import storage


class StorageTests(unittest.TestCase):
    def build_scratch_path(self, name: str) -> Path:
        return Path.cwd() / f".test-{name}-{os.getpid()}-{time.monotonic_ns()}.json"

    def remove_scratch_path(self, path: Path) -> None:
        with suppress(OSError):
            path.unlink()
        for temp_file in path.parent.glob(f".{path.name}.*.tmp"):
            with suppress(OSError):
                temp_file.unlink()

    def test_profiles_write_is_atomic_and_readable(self) -> None:
        path = self.build_scratch_path("profiles")
        try:
            storage.write_pubg_profiles(path, {"123": "PlayerOne"})

            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"123": "PlayerOne"})
            self.assertEqual(storage.load_pubg_profiles(path), {"123": "PlayerOne"})
            self.assertEqual(list(path.parent.glob(f".{path.name}.*.tmp")), [])
        finally:
            self.remove_scratch_path(path)

    def test_watchlist_loader_normalizes_and_limits_items(self) -> None:
        path = self.build_scratch_path("watchlist")
        try:
            raw_items = [
                {"player": "One", "platform": "steam"},
                {"player": "one", "platform": "steam"},
                {"player": "Two", "platform": "bad-platform"},
                {"player": "bad name", "platform": "steam"},
                {"player": ""},
            ]
            path.write_text(json.dumps({"123": raw_items, "not-a-user-id": raw_items}), encoding="utf-8")

            watchlist = storage.load_pubg_watchlist(path)

            self.assertEqual(list(watchlist), ["123"])
            self.assertEqual([item["player"] for item in watchlist["123"]], ["One", "Two"])
            self.assertEqual(watchlist["123"][1]["platform"], "steam")
        finally:
            self.remove_scratch_path(path)

    def test_profiles_loader_rejects_unsafe_names(self) -> None:
        path = self.build_scratch_path("profiles-invalid")
        try:
            path.write_text(
                json.dumps({"123": "Good_Name-1", "456": "@everyone", "789": "two words"}),
                encoding="utf-8",
            )

            self.assertEqual(storage.load_pubg_profiles(path), {"123": "Good_Name-1"})
        finally:
            self.remove_scratch_path(path)


if __name__ == "__main__":
    unittest.main()
