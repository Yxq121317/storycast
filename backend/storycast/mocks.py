"""Import every feature mock-fixture module so their handlers register at startup.

Each feature module owns its deterministic fixtures (``storycast/story/mock.py``,
``storycast/characters/mock.py`` ...).  Registration is an import side effect; this
module is imported once by ``api.app`` so that offline tests and demos always have
schema-valid fixtures for every task.  A module that does not exist yet is skipped
(useful while parallel feature branches land one by one).
"""

from __future__ import annotations

import importlib
import logging

logger = logging.getLogger("storycast.mocks")

FEATURE_MOCK_MODULES = (
    "storycast.story.mock",
    "storycast.characters.mock",
    "storycast.dialogue.mock",
    "storycast.interactive.mock",
    "storycast.quality.mock",
)


def register_all() -> list[str]:
    loaded: list[str] = []
    for name in FEATURE_MOCK_MODULES:
        try:
            importlib.import_module(name)
            loaded.append(name)
        except ImportError:
            logger.debug("mock module %s not available yet", name)
        except Exception:  # pragma: no cover - a broken fixture must not break startup
            logger.warning("mock module %s failed to import", name, exc_info=True)
    return loaded


register_all()

__all__ = ["FEATURE_MOCK_MODULES", "register_all"]
