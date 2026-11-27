"""Prompt scaffolding shared by every feature task.

Prompts are split per feature (``prompts/story.py``, ``prompts/characters.py`` ...)
so that each pipeline owns its own wording; this module only provides the common
persona, message assembly and a machine-readable JSON contract derived from the
Pydantic schema — which is the first of the three defences against malformed output.
"""

from __future__ import annotations

from typing import Any, Union, get_args, get_origin

from pydantic import BaseModel

from ..llm.base import Message

SYSTEM_PERSONA = (
    "你是 StoryCast 的资深幼儿绘本创作团队：儿童文学作家 + 幼教教研员 + 插画导演。"
    "你的读者是 3-6 岁的幼儿，使用者是幼儿园老师。"
    "写作要求：句子短、画面感强、有重复句式与拟声词，适合朗读；情节正向、无恐怖与暴力；"
    "每一页只推进一个清晰的画面动作。"
    "你只输出任务要求的 JSON，不输出 Markdown 代码块、不解释。"
)

TYPE_NAMES = {
    str: "string",
    int: "integer",
    float: "number",
    bool: "boolean",
    dict: "object",
    list: "array",
}


def _type_name(annotation: Any) -> str:
    origin = get_origin(annotation)
    if origin is Union:
        inner = [arg for arg in get_args(annotation) if arg is not type(None)]
        names = " | ".join(_type_name(arg) for arg in inner) if inner else "any"
        return names + ("（可空）" if type(None) in get_args(annotation) else "")
    if origin in (list, tuple):
        args = get_args(annotation)
        return f"array<{_type_name(args[0]) if args else 'any'}>"
    if origin is dict:
        return "object"
    if annotation in TYPE_NAMES:
        return TYPE_NAMES[annotation]
    name = getattr(annotation, "__name__", None)
    return name or str(annotation)


def json_contract(schema: type[BaseModel], *, max_enums: int = 12) -> str:
    """Render a compact field contract from a Pydantic model (for the prompt)."""
    lines: list[str] = [f"输出一个 JSON 对象，字段如下（严格按此结构与类型，不要增删字段名）："]
    for name, field in schema.model_fields.items():
        parts = [f'- "{name}": {_type_name(field.annotation)}']
        if field.is_required():
            parts.append("必填")
        else:
            default = field.default
            if default is not None and str(default) not in {"PydanticUndefined", ""}:
                parts.append(f"默认 {default!r}")
        if field.description:
            parts.append(field.description)
        annotation = field.annotation
        args = get_args(annotation)
        if args and all(isinstance(arg, str) for arg in args) and len(args) <= max_enums:
            parts.append("取值 " + "/".join(args))
        lines.append("，".join(parts))
    return "\n".join(lines)


def build_json_messages(
    *,
    task: str,
    system: str,
    user: str,
    schema: type[BaseModel],
    context_hint: str = "",
) -> list[Message]:
    """Assemble the two-message conversation used by every structured task."""
    system_parts = [SYSTEM_PERSONA, f"\n【任务】{task}。", system]
    if context_hint:
        system_parts.append(f"\n【上下文】{context_hint}")
    system_parts.append("\n【输出格式】\n" + json_contract(schema))
    return [
        {"role": "system", "content": "\n".join(system_parts)},
        {"role": "user", "content": user},
    ]


def build_text_messages(*, task: str, system: str, user: str, context_hint: str = "") -> list[Message]:
    """Assemble the conversation for free-form text tasks (dialogue replies)."""
    system_parts = [SYSTEM_PERSONA, f"\n【任务】{task}。", system]
    if context_hint:
        system_parts.append(f"\n【上下文】{context_hint}")
    return [
        {"role": "system", "content": "\n".join(system_parts)},
        {"role": "user", "content": user},
    ]


def clip(text: str, limit: int) -> str:
    """Truncate long context blocks without breaking the prompt budget."""
    text = text or ""
    if limit <= 0 or len(text) <= limit:
        return text
    return text[: max(0, limit - 12)] + "\n…（已截断）"


__all__ = [
    "SYSTEM_PERSONA",
    "build_json_messages",
    "build_text_messages",
    "clip",
    "json_contract",
]
