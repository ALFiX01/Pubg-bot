import unittest

from models import PubgWatchItem
from player_names import validate_player_name


class PlayerNameTests(unittest.TestCase):
    def test_accepts_safe_pubg_names(self) -> None:
        validation = validate_player_name(" DiKangPW-122 ")

        self.assertTrue(validation.is_valid)
        self.assertEqual(validation.value, "DiKangPW-122")

    def test_rejects_mentions_links_and_whitespace(self) -> None:
        for value in ("@everyone", "https://example.com/name", "two words", "`Player`", "玩家"):
            with self.subTest(value=value):
                self.assertFalse(validate_player_name(value).is_valid)

    def test_watch_item_creation_rejects_invalid_player_name(self) -> None:
        with self.assertRaises(ValueError):
            PubgWatchItem.create("bad name", "steam", "not banned")


if __name__ == "__main__":
    unittest.main()
