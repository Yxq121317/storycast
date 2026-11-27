"""Role-play dialogue engine: RAG retrieval -> in-character reply -> faithfulness audit.

Package layout (owner: dialogue/RAG teammate):

* ``prompts``      in ``storycast/prompts/dialogue.py``
* ``engine.py``    session memory + retrieval + streaming reply
* ``faithfulness.py`` rule checks + LLM judge -> FaithfulnessReport
* ``service.py``   session/message persistence, memory snapshot
* ``mock.py``      deterministic fixtures

Routes live in ``storycast/api/routes/dialogue.py``.
"""
