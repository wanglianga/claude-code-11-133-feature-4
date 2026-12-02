"""只读日历订阅 API。

路由
----
* ``GET  /api/sources`` — 源端可订阅源列表与快照号/序号/保留位。
* ``GET  /api/subscriptions`` — 当前账号的订阅列表（含镜像数、孤儿备注数）。
* ``POST /api/subscriptions`` — 订阅一个源（初始即完整同步；两协议从完整清单起）。
* ``POST /api/subscriptions/{id}/sync`` — 同步（snapshot 完整对账 / incremental 连续增量）。
* ``POST /api/subscriptions/{id}/rebuild`` — 强制完整重建（保留备注，按源号挂回）。
* ``POST /api/subscriptions/{id}/cancel`` — 取消订阅（移除可见镜像、保留私密备注）。
* ``POST /api/subscriptions/{id}/resubscribe`` — 重新激活已取消订阅。
* ``GET  /api/subscriptions/{id}/mirror`` — 查看镜像事件（含备注归属/本地颜色）。
* ``GET  /api/subscriptions/{id}/stats`` — 对账指标（镜像数、孤儿备注、字节/访问比较）。
``注释（本地私密）``
* ``GET  /api/annotations`` — 列出本人全部备注（可按 status/source 过滤）。
* ``PUT  /api/annotations/{source_id}/{source_event_no}`` — 登记/更新本地颜色与私密备注。
* ``DELETE /api/annotations/{source_id}/{source_event_no}`` — 清除备注（用户处理后）。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import subscriptions as subsvc
from ..database import get_db
from ..deps import get_current_user
from ..models import Calendar, Event, MirrorAnnotation, Subscription, User
from ..schemas import AnnotationRequest, SubscribeRequest, SyncRequest
from ..source_sim import SOURCE, SourceError

router = APIRouter(prefix="/api", tags=["subscriptions"])


@router.get("/sources")
def list_sources(user: User = Depends(get_current_user)):
    """只读源命名空间清单（源身份、当前快照号、序号、日志保留位）。"""
    return {"sources": SOURCE.list_sources()}


def _count_orphan_notes(db: Session, user: User, source_id: str) -> int:
    return len(
        db.scalars(
            select(MirrorAnnotation).where(
                MirrorAnnotation.owner_id == user.id,
                MirrorAnnotation.source_id == source_id,
                MirrorAnnotation.status == "orphaned",
            )
        ).all()
    )


@router.get("/subscriptions")
def list_subscriptions(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    rows = db.scalars(
        select(Subscription).where(Subscription.owner_id == user.id).order_by(Subscription.id)
    ).all()
    out = []
    for s in rows:
        mirror_count = len(subsvc.mirror_events(db, s)) if s.is_active else 0
        out.append(
            subsvc.subscription_dict(
                s, mirror_count=mirror_count, orphan_count=_count_orphan_notes(db, user, s.source_id)
            )
        )
    return {"subscriptions": out}


@router.post("/subscriptions", status_code=201)
def create_subscription(
    body: SubscribeRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    try:
        sub = subsvc.create_subscription(
            db, user, body.source_id, protocol=body.protocol, color=body.color
        )
    except subsvc.SubscriptionError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.to_dict()) from exc
    except SourceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.to_dict()) from exc
    return {
        "subscription": subsvc.subscription_dict(
            sub, mirror_count=len(subsvc.mirror_events(db, sub)), orphan_count=0
        )
    }


def _owned(db: Session, user: User, sub_id: int) -> Subscription:
    try:
        return subsvc.get_owned_subscription(db, user, sub_id)
    except subsvc.SubscriptionError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.to_dict()) from exc


@router.post("/subscriptions/{sub_id}/sync")
def sync(
    sub_id: int,
    body: SyncRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    sub = _owned(db, user, sub_id)
    client = subsvc.InProcessSourceClient()
    mode = body.mode
    if mode == "auto":
        mode = "incremental" if sub.protocol == "incremental" else "snapshot"
    try:
        # 先做代数守卫：旧代次（已被取消/重建）批次优先返回“代数已变”，
        # 明确丢弃、绝不挂回；再判断是否仍生效。
        if body.expected_generation is not None and body.expected_generation != sub.generation:
            raise subsvc.SubscriptionError(
                409,
                "SUBSCRIPTION_CANCELLED_OR_STALE",
                f"订阅代数已变（当前 {sub.generation}，批次 {body.expected_generation}）："
                "该批次来自已取消/过期订阅，已丢弃，不会重新挂回",
                extra={"current_generation": sub.generation, "batch_generation": body.expected_generation},
            )
        if not sub.is_active:
            raise subsvc.SubscriptionError(409, "SUBSCRIPTION_INACTIVE", "订阅已取消；请先重新激活")
        if mode == "incremental":
            result = subsvc.sync_incremental(
                db, sub, client,
                expected_generation=body.expected_generation,
                rebuild_if_expired=body.rebuild_if_expired,
                page_size=body.page_size,
            )
        else:
            result = subsvc.sync_snapshot(
                db, sub, client,
                expected_generation=body.expected_generation,
                page_size=body.page_size,
            )
    except subsvc.SubscriptionError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.to_dict()) from exc
    except SourceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.to_dict()) from exc
    db.refresh(sub)
    result["subscription"] = subsvc.subscription_dict(
        sub, mirror_count=len(subsvc.mirror_events(db, sub)),
        orphan_count=_count_orphan_notes(db, user, sub.source_id),
    )
    return result


@router.post("/subscriptions/{sub_id}/rebuild")
def rebuild(
    sub_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    sub = _owned(db, user, sub_id)
    try:
        result = subsvc.full_rebuild(db, user, sub_id, client=subsvc.InProcessSourceClient())
    except subsvc.SubscriptionError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.to_dict()) from exc
    except SourceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.to_dict()) from exc
    db.refresh(sub)
    result["subscription"] = subsvc.subscription_dict(
        sub, mirror_count=len(subsvc.mirror_events(db, sub)),
        orphan_count=_count_orphan_notes(db, user, sub.source_id),
    )
    return result


@router.post("/subscriptions/{sub_id}/cancel")
def cancel(sub_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    try:
        return subsvc.cancel_subscription(db, user, sub_id)
    except subsvc.SubscriptionError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.to_dict()) from exc


@router.post("/subscriptions/{sub_id}/resubscribe")
def resubscribe(sub_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    try:
        sub = subsvc.resubscribe(db, user, sub_id, client=subsvc.InProcessSourceClient())
    except subsvc.SubscriptionError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.to_dict()) from exc
    except SourceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.to_dict()) from exc
    db.refresh(sub)
    return {
        "subscription": subsvc.subscription_dict(
            sub, mirror_count=len(subsvc.mirror_events(db, sub)),
            orphan_count=_count_orphan_notes(db, user, sub.source_id),
        )
    }


@router.get("/subscriptions/{sub_id}/mirror")
def mirror(sub_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """查看镜像事件；附本地颜色/私密备注归属（备注键为源身份+源事件号）。"""
    sub = _owned(db, user, sub_id)
    evs = subsvc.mirror_events(db, sub)
    annots = subsvc.annotation_map(db, user, sub.source_id)
    items = []
    for e in evs:
        a = annots.get(e.source_event_no)
        items.append(
            {
                "event": {
                    "uid": e.uid,
                    "title": e.title,
                    "start_utc_min": e.start_utc_min,
                    "end_utc_min": e.end_utc_min,
                    "revision": e.revision,
                    "source_event_no": e.source_event_no,
                    "source_id": e.source_id,
                    "origin": e.origin,
                    "is_mirror": True,
                },
                "local_color": a.color if a else None,
                "private_note": a.note if a else "",
                "annotation_status": a.status if a else None,
            }
        )
    return {
        "subscription": subsvc.subscription_dict(sub, mirror_count=len(evs)),
        "items": items,
        "orphaned_annotations": [
            subsvc.annotation_dict(a)
            for a in subsvc.list_annotations(db, user, status="orphaned", source_id=sub.source_id)
        ],
    }


@router.get("/subscriptions/{sub_id}/stats")
def stats(
    sub_id: int,
    page_size: int = Query(default=50, ge=1, le=1000),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """对账指标：镜像数 + 完整清单实际内容字节 vs 增量变更字节/访问次数。

    用于验收「千项日历只改两项删一项：比较实际内容字节与对账访问」。
    """
    sub = _owned(db, user, sub_id)
    client = subsvc.InProcessSourceClient()
    snap = client.snapshot(sub.source_id)
    mirror_count = len(subsvc.mirror_events(db, sub))
    snapshot_bytes = client.content_bytes(sub.source_id, snap["snapshot_id"], page_size)
    snapshot_pages = (snap["total"] + page_size - 1) // page_size or 1
    # 增量自上次游标以来的变更数与其序列化字节（仅列变更，不含全量）
    try:
        feed = client.changes(sub.source_id, sub.cursor, 500)
        inc = feed["changes"]
        incremental_bytes = len(subsvc.export_bytes(feed)) if feed else 0
        incremental_requests = 1 if not feed.get("has_more") else 2
    except SourceError:
        inc = []
        incremental_bytes = 0
        incremental_requests = 1
    return {
        "subscription_id": sub.id,
        "source_id": sub.source_id,
        "mirror_count": mirror_count,
        "snapshot_id": snap["snapshot_id"],
        "source_total": snap["total"],
        "cursor": sub.cursor,
        "latest_seq": snap["latest_seq"],
        "full_listing_bytes": snapshot_bytes,
        "full_listing_requests": snapshot_pages,
        "incremental_bytes": incremental_bytes,
        "incremental_requests": incremental_requests,
        "pending_changes": len(inc),
    }


# ---------------------------------------------------------------------------
# 备注（本地私密）
# ---------------------------------------------------------------------------

@router.get("/annotations")
def list_annotations(
    status: str | None = Query(default=None),
    source_id: str | None = Query(default=None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    rows = subsvc.list_annotations(db, user, status=status, source_id=source_id)
    return {"annotations": [subsvc.annotation_dict(a) for a in rows]}


@router.put("/annotations/{source_id}/{source_event_no}")
def upsert_annotation(
    source_id: str,
    source_event_no: int,
    body: AnnotationRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    annot = subsvc.upsert_annotation(
        db, user, source_id, source_event_no, color=body.color, note=body.note
    )
    return {"annotation": subsvc.annotation_dict(annot)}


@router.delete("/annotations/{source_id}/{source_event_no}")
def delete_annotation(
    source_id: str,
    source_event_no: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    subsvc.upsert_annotation(db, user, source_id, source_event_no, clear=True)
    return {"ok": True}


# ---------------------------------------------------------------------------
# 只读守护：镜像事件不可编辑（用户不能直接编辑镜像）
# ---------------------------------------------------------------------------

def guard_local_only(db: Session, user: User, uid: str) -> None:
    ev = db.scalar(select(Event).where(Event.uid == uid))
    if ev is not None and (ev.origin or "local") == "mirror":
        raise HTTPException(
            status_code=403,
            detail={
                "error": "MIRROR_READONLY",
                "message": "订阅镜像事件为只读，不能直接编辑或删除；"
                "请在源端变更，或取消订阅。可在镜像事件上登记本地颜色与私密备注。",
                "source_id": ev.source_id,
                "source_event_no": ev.source_event_no,
            },
        )
