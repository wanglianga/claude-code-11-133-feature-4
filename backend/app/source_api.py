"""源端只读 HTTP API（FastAPI 子应用，``/source``）。

把 :mod:`app.source_sim` 暴露成真实的只读订阅源，使镜像订阅/验证脚本可以对
「真实 HTTP 端」发请求（而非仅进程内调用）。所有端点只读，写操作仅存在于
进程内 ``SOURCE``（供开发/验证/测试使用），不在公开 HTTP 上暴露。

端点
----
* ``GET /source/health`` — 源端健康与已注册源列表。
* ``GET /source/sources`` — 列出源命名空间及其快照号/序号/保留位。
* ``GET /source/{source_id}/snapshot`` — 当前快照号与事件总数、清单指纹。
* ``GET /source/{source_id}/events`` — **完整分页清单**（钉住快照号，带明确
  结束标记 ``end_of_list`` 与 ``listing_hash``）。
* ``GET /source/{source_id}/changes`` — **连续变更日志**增量（带最早保留位置，
  跨保留范围返回 410 ``CURSOR_EXPIRED``）。
"""

from __future__ import annotations

from fastapi import APIRouter, FastAPI, Query, Request
from fastapi.responses import JSONResponse

from .source_sim import SOURCE, SourceError

app = FastAPI(
    title="Fictional Calendar Source (read-only)",
    description=(
        "只读日历订阅源模拟端：固定快照号的全量分页清单（明确结束标记）+ "
        "带连续源序号的增量变更日志（最早保留位置，跨范围返回过期）。"
        "事件以 UTC 整数分钟给出起止、标题、单调修订与删除标记；不提供周期/邀请扩展。"
    ),
    version="1.0.0",
)

router = APIRouter(tags=["source"])

@app.exception_handler(SourceError)
async def _source_error_handler(request: Request, exc: SourceError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.to_dict()})


# 注意：子应用由主应用挂载到 ``/source``，故此处路由不再重复加 ``/source`` 前缀。
@router.get("/health")
def health():
    return {"status": "ok", "sources": SOURCE.list_sources()}


@router.get("/sources")
def list_sources():
    return {"sources": SOURCE.list_sources()}


@router.get("/{source_id}/snapshot")
def snapshot(source_id: str):
    try:
        st = SOURCE.get(source_id)
        bundle = SOURCE.snapshot_bundle(source_id)
    except SourceError as exc:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.to_dict()})
    return {
        "source_id": source_id,
        "source_name": st.name,
        "snapshot_id": bundle.snapshot_id,
        "total": bundle.total(),
        "listing_hash": bundle.listing_hash(),
        "latest_seq": st.next_seq - 1,
        "retained_from": st.retained_from,
    }


@router.get("/{source_id}/events")
def events(
    source_id: str,
    snapshot_id: int | None = Query(default=None, description="钉住某快照号；缺省用当前快照"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=1000),
):
    try:
        return SOURCE.listing_page(source_id, snapshot_id, page, page_size)
    except SourceError as exc:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.to_dict()})


@router.get("/{source_id}/changes")
def changes(
    source_id: str,
    cursor: int = Query(default=0, ge=0, description="已消费到的连续源序号（不含）"),
    limit: int = Query(default=100, ge=1, le=500),
):
    try:
        return SOURCE.change_feed(source_id, cursor, limit)
    except SourceError as exc:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.to_dict()})


app.include_router(router)
