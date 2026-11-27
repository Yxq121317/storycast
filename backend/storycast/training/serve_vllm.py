"""Serve the QLoRA adapter through vLLM and point StoryCast at it.

``vLLM`` exposes an OpenAI-compatible ``/v1`` endpoint with LoRA adapters loaded
on top of a base model, which means **no product code changes** are needed: set
``BASE_URL`` / ``API_KEY`` / ``MODEL_NAME`` (the aliases ``config.py`` already
reads) and the normal ``OpenAICompatProvider`` talks to the adapter.

This module is a *configuration helper*, not a long-running service: it prints the
exact command and environment, and can optionally smoke-test an already running
endpoint (``--check``).  Nothing here starts a server or touches the network unless
``--check`` is passed explicitly.

Usage::

    cd backend
    # 1. GPU 机器上启动（示例：1.5B 基座 + 角色识别 adapter）
    python -m storycast.training.serve_vllm \
        --base-model Qwen/Qwen2.5-1.5B-Instruct \
        --adapter .data/training/adapter --port 8000

    # 2. 把打印出的环境变量写进 .env（或直接 export），然后重启 StoryCast
    # LLM_MODE=auto
    # BASE_URL=http://127.0.0.1:8000/v1
    # API_KEY=EMPTY
    # MODEL_NAME=storycast

    # 3. 冒烟测试（endpoint 已启动时）
    python -m storycast.training.serve_vllm --check --port 8000
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from typing import Any

logger = logging.getLogger("storycast.training.serve_vllm")


def build_serve_command(
    *,
    base_model: str,
    adapter_path: str,
    host: str = "0.0.0.0",
    port: int = 8000,
    served_model_name: str = "storycast",
    max_model_len: int = 4096,
    gpu_memory_utilization: float = 0.85,
) -> list[str]:
    """Return the ``vllm serve`` command that loads the base model + LoRA adapter."""
    return [
        "vllm",
        "serve",
        base_model,
        "--host",
        host,
        "--port",
        str(int(port)),
        "--enable-lora",
        "--lora-modules",
        f"{served_model_name}={adapter_path}",
        "--max-lora-rank",
        "32",
        "--max-model-len",
        str(int(max_model_len)),
        "--gpu-memory-utilization",
        str(float(gpu_memory_utilization)),
    ]


def storycast_env(*, port: int = 8000, served_model_name: str = "storycast") -> dict[str, str]:
    """Environment for StoryCast that routes the LLM layer at the vLLM adapter."""
    return {
        "LLM_MODE": "auto",
        "BASE_URL": f"http://127.0.0.1:{int(port)}/v1",
        "API_KEY": "EMPTY",
        "MODEL_NAME": served_model_name,
        "LLM_MODEL": served_model_name,
    }


def check_endpoint(
    *,
    base_url: str = "http://127.0.0.1:8000/v1",
    timeout_s: float = 5.0,
) -> dict[str, Any]:
    """Smoke-test an already running OpenAI-compatible endpoint (never raises)."""
    import httpx

    url = base_url.rstrip("/") + "/models"
    try:
        with httpx.Client(timeout=timeout_s) as client:
            response = client.get(url)
            response.raise_for_status()
            payload = response.json()
        models = [str(item.get("id", "")) for item in payload.get("data") or [] if isinstance(item, dict)]
        return {"ok": True, "url": url, "models": models, "reason": ""}
    except httpx.HTTPError as exc:  # pragma: no cover - network path
        return {"ok": False, "url": url, "models": [], "reason": f"{type(exc).__name__}: {exc}"[:300]}


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse the command line."""
    parser = argparse.ArgumentParser(
        prog="python -m storycast.training.serve_vllm",
        description="打印 vLLM LoRA serving 命令与 StoryCast 环境配置；--check 冒烟测试已有 endpoint",
    )
    parser.add_argument("--base-model", default="Qwen/Qwen2.5-1.5B-Instruct")
    parser.add_argument("--adapter", default=".data/training/adapter", help="QLoRA adapter 目录")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--served-model-name", default="storycast")
    parser.add_argument("--max-model-len", type=int, default=4096)
    parser.add_argument("--gpu-memory-utilization", type=float, default=0.85)
    parser.add_argument("--check", action="store_true", help="对已启动的 endpoint 做 /v1/models 冒烟测试")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Print the serving command/env, optionally smoke-testing a running endpoint."""
    args = parse_args(argv)
    command = build_serve_command(
        base_model=args.base_model,
        adapter_path=args.adapter,
        host=args.host,
        port=args.port,
        served_model_name=args.served_model_name,
        max_model_len=args.max_model_len,
        gpu_memory_utilization=args.gpu_memory_utilization,
    )
    payload: dict[str, Any] = {
        "ok": True,
        "command": command,
        "env": storycast_env(port=args.port, served_model_name=args.served_model_name),
        "notes": [
            "需先 pip install -r backend/requirements-train.txt（含 vllm）",
            "adapter 由 train_qlora.py 产出；基座必须与训练时一致",
            "环境变量写入 .env 后重启后端，/api/health 的 llm 会显示 MODEL_NAME",
            "训练数据只有角色识别任务，对话/故事生成质量可能不如通用大模型，演示时可分开配置",
        ],
    }
    if args.check:
        payload["check"] = check_endpoint(
            base_url=f"http://127.0.0.1:{int(args.port)}/v1",
        )
        if not payload["check"]["ok"]:
            payload["ok"] = False
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if payload["ok"] else 1


if __name__ == "__main__":  # pragma: no cover - CLI
    sys.exit(main())
