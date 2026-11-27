"""Character pipeline: multi-modal extraction -> prompt confirmation -> AIGC image -> cutout.

Package layout (owner: character teammate):

* ``extractor.py``  LLM character/prop extraction (text + optional picture; VLM degrade)
* ``imagegen.py``   DashScope Wanx adapter + offline SVG character painter + cache
* ``cutout.py``     one-click transparent background removal (flood-fill + feather,
                    optional rembg) -> transparent PNG asset
* ``service.py``    card CRUD, prompt confirm, asset generation, avatar binding
* ``mock.py``       deterministic fixtures

Routes live in ``storycast/api/routes/characters.py``.
"""
