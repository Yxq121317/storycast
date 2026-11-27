"""Story pipeline: outline -> per-page generation -> memory -> review / rewrite / continue.

Package layout (owner: story teammate):

* ``memory.py``       StoryMemory update rules (bible, rolling summary, character state, foreshadow)
* ``prompts``         in ``storycast/prompts/story.py``
* ``orchestrator.py`` async pipeline emitting SSE frames, persists run + pages
* ``service.py``      review / rewrite / continue / versioning / rollback
* ``mock.py``         deterministic fixtures registered with ``storycast.llm.mock``

All routes are in ``storycast/api/routes/story.py``.
"""
