"""LLM-driven interactive page generation (HTML/CSS/JS), preview and insertion.

Package layout (owner: interactive teammate):

* ``prompts``      in ``storycast/prompts/interactive.py``
* ``templates.py`` offline, dependency-free templates (tap / drag / quiz / sort / reveal)
* ``generator.py`` LLM generation + sanitisation + fallback to templates
* ``service.py``   persistence, approval, page insertion
* ``mock.py``      deterministic fixtures

Routes live in ``storycast/api/routes/interactive.py``.
"""
