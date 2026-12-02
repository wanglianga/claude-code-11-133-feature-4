"""源模拟端「写/admin」端点（仅本地开发/验证用，默认由开关启用）。

真实合作方源是只读的；这里的写操作只用于**驱动本地模拟端**，让验证脚本能通过
HTTP 制造「源删除一场会议」「源改事件」「推进日志保留位使游标过期」等场景。
生产语义下 ``/source`` 仍严格只读，本 admin 端点挂在 ``/source-admin`` 且受
``SOURCE_ADMIN_ENABLED`` 开关控制（默认关闭）；docker compose 的本地部署会打开它。
"""

from __future__ import annotations

import os

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse

from .source_seed import seed_source
from .source_sim import SOURCE, SourceError, SourceStore

_ENABLED = os.environ.get("SOURCE_ADMIN_ENABLED", "0") in ("1", "true", "yes")

app = FastAPI(
    title="Source Simulator Admin (dev/verify only)",
    description="仅本地开发/验证使用：驱动只读源模拟端产生变更/删除/保留位推进/协议冲突。",
    version="1.0.0",
)

router = APIRouter(tags=["source-admin"])


@app.exception_handler(SourceError)
async def _source_error_handler(request: Request, exc: SourceError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.to_dict()})


def _guarded():
    if not _ENABLED:
        raise SourceError(
            403,
            "SOURCE_ADMIN_DISABLED",
            "源 admin 端点未启用（本地开发/验证需设置 SOURCE_ADMIN_ENABLED=1；生产应保持关闭）",
        )


@router.post("/reset")
def reset():
    _guarded()
    SOURCE.reset()
    counts = seed_source(reset=False)
    return {"ok": True, "counts": counts}


@router.post("/{source_id}/upsert")
def upsert(
    source_id: str,
    body: dict,
):
    """body: {source_event_no?, title, start_utc_min, end_utc_min, revision?, allow_reuse?}"""
    _guarded()
    try:
        ev = SOURCE.upsert(
            source_id,
            body.get("source_event_no"),
            body["title"],
            int(body["start_utc_min"]),
            int(body["end_utc_min"]),
            revision=body.get("revision"),
            allow_reuse=bool(body.get("allow_reuse", False)),
        )
    except KeyError as exc:
        raise SourceError(422, "BAD_BODY", f"缺少字段 {exc}") from exc
    return {"ok": True, "event": ev.to_dict(), "snapshot_id": SOURCE.snapshot_id(source_id), "latest_seq": SOURCE.latest_seq(source_id)}


@router.post("/{source_id}/delete/{source_event_no}")
def delete(source_id: str, source_event_no: int):
    _guarded()
    ev = SOURCE.delete(source_id, source_event_no)
    return {"ok": True, "event": ev.to_dict(), "snapshot_id": SOURCE.snapshot_id(source_id), "latest_seq": SOURCE.latest_seq(source_id)}


@router.post("/{source_id}/trim")
def trim(source_id: str, body: dict):
    """body: {keep_from_seq} —— 推进日志最早保留位置，使旧游标过期。"""
    _guarded()
    keep = int(body.get("keep_from_seq", 1))
    SOURCE.trim(source_id, keep)
    st = SOURCE.get(source_id)
    return {"ok": True, "retained_from": st.retained_from, "latest_seq": st.next_seq - 1}


@router.post("/{source_id}/bulk")
def bulk(source_id: str, body: dict):
    """一次性灌入 N 条事件（验证「千项日历」对账字节/访问）。body: {count, start_event_no?}"""
    _guarded()
    count = int(body.get("count", 0))
    start = int(body.get("start_event_no", 1))
    st: SourceStore = SOURCE.get_or_create(source_id, body.get("name", source_id))
    for i in range(count):
        no = start + i
        try:
            st.upsert(no, f"{source_id}-{no}", 60 + (no % 1000) * 60, 90 + (no % 1000) * 60)
        except SourceError:
            raise
    return {"ok": True, "count": count, "snapshot_id": SOURCE.snapshot_id(source_id), "latest_seq": SOURCE.latest_seq(source_id)}


app.include_router(router)
