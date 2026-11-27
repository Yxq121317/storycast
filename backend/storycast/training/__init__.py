"""Fine-tuning & evaluation: long-tail dataset builder, QLoRA script, NER-style eval.

Owner: quality & training teammate.

* ``data.py``            build instruction/JSONL data for character recognition
                         (teacher-confirmed cards + synthetic long-tail cases:
                         missing character / merged characters)
* ``prepare_dataset.py`` CLI entry point
* ``train_qlora.py``     QLoRA (PEFT + transformers + trl) training script — documented,
                         not executed on the demo machine (no GPU)
* ``evaluate.py``        span-level precision/recall/F1 + JSON compliance before/after
* ``serve_vllm.py``      OpenAI-compatible serving notes/script
"""
