"""SSE framing helpers shared by the streaming endpoints (story generation, dialogue).

Wire format — one event per frame, JSON payload::

    event: page_delta
    data: {"index": 3, "text": "小兔子…", "ts": "2026-11-25T06:00:00Z"}

The frontend subscribes with ``EventSource`` (GET) or ``fetch`` + ReadableStream
(POST), so no custom protocol is needed and the browser devtools show the timeline
natively.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterable
from typing import Any

from fastapi.responses import StreamingResponse

from ..schemas.common import utc_now

SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
    "Content-Type": "text/event-stream; charset=utf-8",
}


def frame(event: str, data: dict[str, Any] | None = None) -> str:
    """Encode one SSE frame."""
    payload = dict(data or {})
    payload.setdefault("ts", utc_now())
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def comment(text: str = "keep-alive") -> str:
    """SSE comment line — keeps proxies from closing idle connections."""
    return f": {text}\n\n"


def sse_response(frames: AsyncIterator[str] | Iterable[str]) -> StreamingResponse:
    return StreamingResponse(frames, media_type="text/event-stream", headers=SSE_HEADERS)


__all__ = ["SSE_HEADERS", "comment", "frame", "sse_response"]
