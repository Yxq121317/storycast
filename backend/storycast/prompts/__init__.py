"""Prompt templates, split per feature so parallel work never collides.

* ``base.py``        persona, message assembly, JSON contract rendering
* ``story.py``       outline / page / rewrite / continue / memory summarisation
* ``characters.py``  character & prop extraction, visual prompt writing
* ``dialogue.py``    role-play system prompt, faithfulness judge
* ``interactive.py`` interactive page generation
* ``quality.py``     evaluation / dataset task prompts
"""
