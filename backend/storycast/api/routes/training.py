"""Fine-tuning / eval data routes (owner: quality & training).

* ``POST /training/dataset``  build the character-recognition LoRA dataset
  (database cases + synthetic long-tail cases) and return the statistics report.
* ``GET  /training/dataset``  latest dataset report.

The heavy work runs through ``asyncio.to_thread`` because it touches SQLite and
the filesystem; the route itself only validates input and maps errors to the
contract codes (404 / validation_error).
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ...config import Settings
from ...schemas.metrics import TrainingDatasetReport
from ...storage.db import Storage
from ...training.data import build_dataset, load_latest_report
from ..deps import get_app_settings, get_storage_dep

router = APIRouter(tags=["training"])


class TrainingDatasetRequest(BaseModel):
    """Body of ``POST /training/dataset`` (all fields optional)."""

    book_id: str = Field(default="", description="只导出指定书籍；留空导出全部书籍")
    output_path: str = Field(
        default="",
        description="JSONL 输出路径（必须位于 STORYCAST_DATA_DIR 内）；留空使用默认路径",
    )


@router.post("/training/dataset", response_model=TrainingDatasetReport)
async def create_training_dataset(
    payload: TrainingDatasetRequest | None = None,
    settings: Settings = Depends(get_app_settings),
    storage: Storage = Depends(get_storage_dep),
) -> TrainingDatasetReport:
    """Build the LoRA long-tail dataset and return the statistics report."""
    request = payload or TrainingDatasetRequest()
    book_id = (request.book_id or "").strip()
    if book_id and storage.get("books", book_id) is None:
        raise HTTPException(404, detail=f"book not found: {book_id}")
    return await asyncio.to_thread(
        build_dataset,
        settings=settings,
        storage=storage,
        book_id=book_id,
        output_path=(request.output_path or "").strip() or None,
    )


@router.get("/training/dataset", response_model=TrainingDatasetReport)
def get_training_dataset_report(settings: Settings = Depends(get_app_settings)) -> TrainingDatasetReport:
    """Return the last dataset report (404 before the first build)."""
    report = load_latest_report(settings)
    if report is None:
        raise HTTPException(404, detail="还没有生成过微调数据集，请先调用 POST /api/training/dataset")
    return report


__all__ = ["TrainingDatasetRequest", "router"]
