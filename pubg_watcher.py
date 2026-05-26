"""Compatibility module for the PUBG watcher.

The implementation was split into smaller modules. Keep this import path so
existing code can still use ``from pubg_watcher import PubgBanWatcher``.
"""

from watcher import PubgBanWatcher

__all__ = ["PubgBanWatcher"]


def main() -> None:
    from bot import main as run_bot

    run_bot()


if __name__ == "__main__":
    main()
