"""只读订阅镜像领域服务。

两条协议（开发者确定主协议 = **快照对账** ``snapshot`` 为主，``incremental``
为对少量变更更省传输的替代路径）：

* ``snapshot``（主协议）：每次同步拉取**完整分页清单**（钉住同一 ``snapshot_id``），
  **全部页齐后**才进入暂存区核对，最后整体提交。重复传大量未变事件，
  但能独立核总清单（``listing_hash`` 全量指纹）——对账鲁棒、不依赖源端日志
  连续性与保留位。
* ``incremental``：使用服务端保留的**连续变更游标**（``cursor``）增量拉取。
  节省少量变更时的传输，但须维护连续进度、删除墓碑与**游标过期**后的完整
  重建。**只有连续批全部提交后**才推进游标；断流重试不重复创建；旧修订
  不得覆盖新修订。

共同的不变量（两条协议都满足）：

1. **先暂存、后确认**：新状态先在暂存区（内存 diff）核对，完整清单全部页齐
   后才确认缺失项删除；增量只有连续批全部提交后才推进游标。中断/取消不会
   留下半套镜像（所有写入在单一事务内提交）。
2. **断流重试不重复创建**：镜像事件键 = ``(subscription_id, source_event_no)``
   唯一约束；同一键再次同步走更新而非新建。
3. **旧修订不得覆盖新修订**：镜像 ``revision`` 单调，``source_revision`` 更大
   才更新；到达更旧修订的变更被忽略。
4. **墓碑**：源删除事件后镜像行移除（可见镜像消失），但私密备注保留并转
   ``orphaned``；事件号源内不复用，后来同名事件不会自动挂回旧备注。
5. **代数守卫**：订阅/重建递增 ``generation``；旧代次的写入被丢弃 —— 取消
   订阅后后台旧批次不得重新挂回；重建中取消不会残留。
6. **分页期间源变化不混快照**：完整清单钉住 ``snapshot_id``，源在翻页期间
   改动只进入下一轮（本轮后半页仍是原快照）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .models import Calendar, Event, MirrorAnnotation, Subscription, User, new_uid
from .source_sim import SOURCE, SourceError, SourceStore, export_bytes


class SubscriptionError(Exception):
    def __init__(self, status_code: int, error: str, message: str, extra: dict[str, Any] | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.error = error
        self.message = message
        self.extra = extra or {}

    def to_dict(self) -> dict[str, Any]:
        body = {"error": self.error, "message": self.message}
        body.update(self.extra)
        return body


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# 序列化
# ---------------------------------------------------------------------------

def subscription_dict(s: Subscription, *, mirror_count: int | None = None, orphan_count: int | None = None) -> dict[str, Any]:
    return {
        "id": s.id,
        "owner_id": s.owner_id,
        "source_id": s.source_id,
        "source_name": s.source_name,
        "calendar_id": s.calendar_id,
        "protocol": s.protocol,
        "color": s.color,
        "is_active": s.is_active,
        "generation": s.generation,
        "cursor": s.cursor,
        "snapshot_id": s.snapshot_id,
        "listing_hash": s.listing_hash,
        "last_sync_at": s.last_sync_at.isoformat() if s.last_sync_at else None,
        "last_sync_mode": s.last_sync_mode,
        "mirror_count": mirror_count,
        "orphaned_note_count": orphan_count,
        "created_at": s.created_at.isoformat() if s.created_at else None,
    }


def annotation_dict(a: MirrorAnnotation) -> dict[str, Any]:
    return {
        "id": a.id,
        "source_id": a.source_id,
        "source_event_no": a.source_event_no,
        "color": a.color,
        "note": a.note,
        "status": a.status,
        "last_title": a.last_title,
        "last_start_utc_min": a.last_start_utc_min,
        "last_end_utc_min": a.last_end_utc_min,
        "updated_at": a.updated_at.isoformat() if a.updated_at else None,
    }


# ---------------------------------------------------------------------------
# 查询/权限
# ---------------------------------------------------------------------------

def get_owned_subscription(db: Session, user: User, subscription_id: int) -> Subscription:
    s = db.get(Subscription, subscription_id)
    if s is None or s.owner_id != user.id:
        raise SubscriptionError(404, "SUBSCRIPTION_NOT_FOUND", f"订阅 {subscription_id} 不存在或不属于当前账号")
    return s


def mirror_events(db: Session, sub: Subscription) -> list[Event]:
    return list(
        db.scalars(
            select(Event).where(
                Event.subscription_id == sub.id,
                Event.origin == "mirror",
            ).order_by(Event.source_event_no)
        ).all()
    )


def annotation_map(db: Session, user: User, source_id: str) -> dict[int, MirrorAnnotation]:
    rows = db.scalars(
        select(MirrorAnnotation).where(
            MirrorAnnotation.owner_id == user.id,
            MirrorAnnotation.source_id == source_id,
        )
    ).all()
    return {a.source_event_no: a for a in rows}


# ---------------------------------------------------------------------------
# 源访问（可注入：进程内 store 或真实 HTTP client，两者接口一致）
# ---------------------------------------------------------------------------

@dataclass
class ListedEvent:
    source_event_no: int
    title: str
    start_utc_min: int
    end_utc_min: int
    revision: int
    deleted: bool = False

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "ListedEvent":
        return cls(
            source_event_no=int(d["source_event_no"]),
            title=d["title"],
            start_utc_min=int(d["start_utc_min"]),
            end_utc_min=int(d["end_utc_min"]),
            revision=int(d["revision"]),
            deleted=bool(d.get("deleted", False)),
        )


class InProcessSourceClient:
    """直接调用进程内 ``SourceStore``（单进程后端/测试用）。"""

    def __init__(self, store: SourceStore = SOURCE):
        self.store = store

    def snapshot(self, source_id: str) -> dict[str, Any]:
        st = self.store.get(source_id)
        b = self.store.snapshot_bundle(source_id)
        return {
            "source_id": source_id,
            "source_name": st.name,
            "snapshot_id": b.snapshot_id,
            "total": b.total(),
            "listing_hash": b.listing_hash(),
            "latest_seq": st.next_seq - 1,
            "retained_from": st.retained_from,
        }

    def page(self, source_id: str, snapshot_id: int, page: int, page_size: int) -> dict[str, Any]:
        return self.store.listing_page(source_id, snapshot_id, page, page_size)

    def changes(self, source_id: str, cursor: int, limit: int) -> dict[str, Any]:
        return self.store.change_feed(source_id, cursor, limit)

    def content_bytes(self, source_id: str, snapshot_id: int, page_size: int) -> int:
        """完整清单的「实际内容字节」：逐页序列化累加（钉住同一快照）。"""
        total = 0
        page = 1
        while True:
            p = self.page(source_id, snapshot_id, page, page_size)
            total += len(export_bytes(p))
            if not p["has_more"]:
                break
            page += 1
        return total


class HttpSourceClient:
    """对真实 ``/source`` HTTP 端点发请求（E2E/跨服务验收用）。"""

    def __init__(self, base_url: str):
        import httpx  # 延迟导入：仅 E2E 场景需要

        self._client = httpx.Client(base_url=base_url.rstrip("/"), timeout=20)

    def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        r = self._client.get(path, params=params)
        if r.status_code >= 400:
            detail = r.json().get("detail", {})
            raise SourceError(r.status_code, detail.get("error", "SOURCE_HTTP_ERROR"), detail.get("message", r.text), extra=detail)
        return r.json()

    def snapshot(self, source_id: str) -> dict[str, Any]:
        return self._get(f"/source/{source_id}/snapshot")

    def page(self, source_id: str, snapshot_id: int, page: int, page_size: int) -> dict[str, Any]:
        return self._get(
            f"/source/{source_id}/events",
            {"snapshot_id": snapshot_id, "page": page, "page_size": page_size},
        )

    def changes(self, source_id: str, cursor: int, limit: int) -> dict[str, Any]:
        return self._get(f"/source/{source_id}/changes", {"cursor": cursor, "limit": limit})

    def content_bytes(self, source_id: str, snapshot_id: int, page_size: int) -> int:
        total = 0
        page = 1
        while True:
            p = self.page(source_id, snapshot_id, page, page_size)
            total += len(export_bytes(p))
            if not p["has_more"]:
                break
            page += 1
        return total


# ---------------------------------------------------------------------------
# 暂存区 + 提交（两条协议共用）
# ---------------------------------------------------------------------------

@dataclass
class StagingResult:
    created: int = 0
    updated: int = 0
    removed: int = 0
    resurrected_skipped: int = 0
    stale_skipped: int = 0  # 旧修订到达，忽略
    orphaned_notes: int = 0
    notes_reattached: int = 0


@dataclass
class _Plan:
    """内存暂存计划：不触碰 DB，先在内存算好，核对通过后一次提交。"""

    upserts: dict[int, ListedEvent] = field(default_factory=dict)  # 源号 -> 目标事件态
    missing_source_nos: set[int] = field(default_factory=set)      # 源已无（待删镜像）
    stats: StagingResult = field(default_factory=StagingResult)


def _mirror_key(sub: Subscription, source_event_no: int) -> str:
    # 稳定 uid：同一订阅内同一源事件号始终映射到同一镜像 uid（断流重试不重复建）
    return f"m{'_'.join([str(sub.id), str(source_event_no)])}"


def _apply_event(db: Session, sub: Subscription, ev: ListedEvent) -> str:
    """把一条源事件写入镜像（按唯一键 upsert）；返回 created/updated/unchanged/stale。"""
    existing = db.scalar(
        select(Event).where(
            Event.subscription_id == sub.id,
            Event.source_event_no == ev.source_event_no,
            Event.origin == "mirror",
        )
    )
    if existing is None:
        mirror = Event(
            uid=new_uid(),
            calendar_id=sub.calendar_id,
            title=ev.title,
            description="",
            created_zone_id="UTC",
            start_utc_min=ev.start_utc_min,
            end_utc_min=ev.end_utc_min,
            duration_min=ev.end_utc_min - ev.start_utc_min,
            revision=ev.revision,
            origin="mirror",
            subscription_id=sub.id,
            source_id=sub.source_id,
            source_event_no=ev.source_event_no,
            mirror_status="active",
            source_revision=ev.revision,
        )
        db.add(mirror)
        return "created"
    # 已存在：旧修订不得覆盖新修订（source_revision 必须严格增大才更新）
    if existing.source_revision is not None and ev.revision <= existing.source_revision:
        if (existing.start_utc_min, existing.end_utc_min, existing.title) != (
            ev.start_utc_min, ev.end_utc_min, ev.title
        ) and ev.revision < existing.source_revision:
            return "stale"
        return "unchanged"
    changed = (existing.title, existing.start_utc_min, existing.end_utc_min) != (
        ev.title, ev.start_utc_min, ev.end_utc_min
    )
    existing.title = ev.title
    existing.start_utc_min = ev.start_utc_min
    existing.end_utc_min = ev.end_utc_min
    existing.duration_min = ev.end_utc_min - ev.start_utc_min
    existing.revision = ev.revision
    existing.source_revision = ev.revision
    existing.mirror_status = "active"
    existing.calendar_id = sub.calendar_id
    return "updated" if changed else "unchanged"


def _remove_mirror(db: Session, sub: Subscription, source_event_no: int) -> bool:
    """移除可见镜像行；对应备注转 orphaned（保留用户私密内容）。"""
    existing = db.scalar(
        select(Event).where(
            Event.subscription_id == sub.id,
            Event.source_event_no == source_event_no,
            Event.origin == "mirror",
        )
    )
    if existing is None:
        return False
    annot = db.scalar(
        select(MirrorAnnotation).where(
            MirrorAnnotation.owner_id == sub.owner_id,
            MirrorAnnotation.source_id == sub.source_id,
            MirrorAnnotation.source_event_no == source_event_no,
        )
    )
    if annot is not None:
        annot.status = "orphaned"
        annot.last_title = existing.title
        annot.last_start_utc_min = existing.start_utc_min
        annot.last_end_utc_min = existing.end_utc_min
    db.delete(existing)
    return True


def _reconcile_annotations(db: Session, sub: Subscription, active_source_nos: set[int]) -> StagingResult:
    """提交后对齐备注归属：存活 -> attached，缺失 -> orphaned；新出现且已有备注 -> 挂回自身源事件。"""
    stats = StagingResult()
    annots = db.scalars(
        select(MirrorAnnotation).where(
            MirrorAnnotation.owner_id == sub.owner_id,
            MirrorAnnotation.source_id == sub.source_id,
        )
    ).all()
    for a in annots:
        if a.source_event_no in active_source_nos:
            if a.status != "attached":
                a.status = "attached"
                stats.notes_reattached += 1
        else:
            if a.status != "orphaned":
                a.status = "orphaned"
                stats.orphaned_notes += 1
    return stats


def _check_generation(sub: Subscription, expected_generation: int | None) -> None:
    if expected_generation is not None and expected_generation != sub.generation:
        raise SubscriptionError(
            409,
            "SUBSCRIPTION_CANCELLED_OR_STALE",
            f"订阅代数已变（当前 {sub.generation}，批次 {expected_generation}）："
            "该批次来自已取消/过期订阅，已丢弃，不会重新挂回",
            extra={"current_generation": sub.generation, "batch_generation": expected_generation},
        )


# ---------------------------------------------------------------------------
# 同步：snapshot 协议（主协议）
# ---------------------------------------------------------------------------

def sync_snapshot(
    db: Session,
    sub: Subscription,
    client,
    *,
    expected_generation: int | None = None,
    page_size: int = 50,
    per_page_hook=None,
) -> dict[str, Any]:
    """完整分页清单对账同步。

    ``per_page_hook(page_dict)`` 供测试在翻页之间制造源端变化，验证「翻页期间
    源变化只进下一轮、不混快照」。
    """
    _check_generation(sub, expected_generation)
    snap_meta = client.snapshot(sub.source_id)
    snapshot_id = snap_meta["snapshot_id"]
    listing_hash = snap_meta["listing_hash"]

    # ---- 阶段 1：全部页拉进暂存区（同一快照号），页齐后才有资格确认删除 ----
    listed: dict[int, ListedEvent] = {}
    page = 1
    pages = 0
    while True:
        p = client.page(sub.source_id, snapshot_id, page, page_size)
        if p.get("snapshot_id") != snapshot_id:
            raise SubscriptionError(
                500,
                "SNAPSHOT_MIXED",
                f"分页返回的快照号 {p.get('snapshot_id')} 与钉住的 {snapshot_id} 不一致，已中止（不得混快照）",
            )
        for e in p["events"]:
            le = ListedEvent.from_dict(e)
            if not le.deleted:
                listed[le.source_event_no] = le
        pages += 1
        if per_page_hook is not None:
            per_page_hook(p)
        if not p["has_more"]:
            if not p.get("end_of_list"):
                raise SubscriptionError(500, "NO_END_MARKER", "完整清单缺少明确结束标记，拒绝确认删除")
            break
        page += 1
        if page > 10_000:  # 防御：分页有界
            raise SubscriptionError(500, "PAGINATION_RUNAWAY", "分页超出上限")

    _check_generation(sub, expected_generation)

    # ---- 阶段 2：暂存计划（内存 diff），核对齐全后一次提交 ----
    existing = mirror_events(db, sub)
    existing_by_no = {e.source_event_no: e for e in existing}
    plan = _Plan()
    for no, le in listed.items():
        plan.upserts[no] = le
    plan.missing_source_nos = set(existing_by_no) - set(listed)

    stats = StagingResult()
    for le in plan.upserts.values():
        r = _apply_event(db, sub, le)
        if r == "created":
            stats.created += 1
        elif r == "updated":
            stats.updated += 1
        elif r == "stale":
            stats.stale_skipped += 1
    for no in plan.missing_source_nos:
        if _remove_mirror(db, sub, no):
            stats.removed += 1

    # ---- 提交 ----
    sub.snapshot_id = snapshot_id
    # 完整清单同步把增量基线对齐到源在钉住快照时的最新序号；下次增量从此之后拉取
    latest_seq = snap_meta.get("latest_seq")
    sub.cursor = int(latest_seq) if latest_seq is not None else sub.cursor
    sub.listing_hash = listing_hash
    sub.last_sync_at = _utcnow()
    sub.last_sync_mode = "snapshot"
    active = set(plan.upserts)
    st = _reconcile_annotations(db, sub, active)
    stats.orphaned_notes += st.orphaned_notes
    stats.notes_reattached += st.notes_reattached
    db.commit()

    return {
        "mode": "snapshot",
        "snapshot_id": snapshot_id,
        "listing_hash": listing_hash,
        "pages": pages,
        "listed_total": len(listed),
        "mirror_total_after": len(plan.upserts),
        "stats": vars(stats),
        "source_latest_seq": snap_meta.get("latest_seq"),
        "source_retained_from": snap_meta.get("retained_from"),
    }


# ---------------------------------------------------------------------------
# 同步：incremental 协议（连续游标）
# ---------------------------------------------------------------------------

def sync_incremental(
    db: Session,
    sub: Subscription,
    client,
    *,
    expected_generation: int | None = None,
    limit: int = 100,
    rebuild_if_expired: bool = True,
    page_size: int = 50,
) -> dict[str, Any]:
    """连续变更游标增量同步。

    * 只有**连续批全部提交**后才推进游标（单一事务提交；任一步失败则不推进）。
    * 游标过期（``CURSOR_EXPIRED``）：按开发者策略安全重建 —— 自动回落完整
      清单重建（``rebuild_if_expired``），或显式拒绝要求调用方重建。
    * 旧修订到达：不覆盖新修订（``_apply_event`` 守卫）。
    * 删除以墓碑形式随日志到达 -> 移除可见镜像、备注转 orphaned。
    """
    _check_generation(sub, expected_generation)
    stats = StagingResult()
    pending = sub.cursor
    committed_batches = 0
    effective_mode = "incremental"

    while True:
        try:
            feed = client.changes(sub.source_id, pending, limit)
        except SourceError as exc:
            if getattr(exc, "error", None) == "CURSOR_EXPIRED":
                if not rebuild_if_expired:
                    raise SubscriptionError(
                        410,
                        "CURSOR_EXPIRED",
                        "增量游标已过期（源端日志保留位之后已丢弃旧变更）；"
                        "不允许猜测后续位置，请改用完整清单重建",
                        extra=getattr(exc, "extra", {}),
                    )
                # 安全重建：完整清单重建后才推进进度
                r = sync_snapshot(db, sub, client, expected_generation=expected_generation, page_size=page_size)
                r["rebuilt_after_expiry"] = True
                r["expired_cursor"] = pending
                # 重建后把增量进度对齐到重建快照对应的最新序号
                sub.cursor = _latest_committed_seq(sub, client)
                sub.last_sync_mode = "rebuild"
                db.commit()
                return r
            raise

        # 连续序号校验：返回的批次必须从 pending+1 起连续
        changes = feed["changes"]
        if changes:
            first_seq = changes[0]["seq"]
            if first_seq != pending + 1:
                raise SubscriptionError(
                    500,
                    "CURSOR_GAP",
                    f"变更批次不连续：期望从序号 {pending + 1} 起，实际首条 {first_seq}；"
                    "拒绝猜测后续位置，请改用完整清单重建",
                )
        # 暂存：把本批变更映射到镜像计划（内存），全部可应用才提交。
        # autoflush=False，故对同一事件在同一批内多次变更时显式 flush，使后续
        # 变更能看到前面的 pending 写入（重复变更/删除晚到不会重复创建）。
        for ch in changes:
            no = int(ch["source_event_no"])
            if ch["kind"] == "delete" or ch.get("deleted"):
                if _remove_mirror(db, sub, no):
                    stats.removed += 1
            else:
                le = ListedEvent.from_dict(ch)
                r = _apply_event(db, sub, le)
                if r == "created":
                    stats.created += 1
                elif r == "updated":
                    stats.updated += 1
                elif r == "stale":
                    stats.stale_skipped += 1
            db.flush()
        new_cursor = feed["next_cursor"]
        # 本批全部提交后统一推进游标（单一事务）
        sub.cursor = new_cursor
        sub.snapshot_id = max(sub.snapshot_id, feed.get("latest_seq", 0))
        sub.last_sync_at = _utcnow()
        sub.last_sync_mode = "incremental"
        active = {e.source_event_no for e in mirror_events(db, sub)}
        st = _reconcile_annotations(db, sub, active)
        stats.orphaned_notes += st.orphaned_notes
        stats.notes_reattached += st.notes_reattached
        db.commit()
        pending = new_cursor
        committed_batches += 1
        if not feed["has_more"]:
            break

    return {
        "mode": effective_mode,
        "cursor_after": sub.cursor,
        "batches": committed_batches,
        "stats": vars(stats),
        "rebuilt_after_expiry": False,
    }


def _latest_committed_seq(sub: Subscription, client) -> int:
    try:
        snap = client.snapshot(sub.source_id)
        return int(snap.get("latest_seq", sub.cursor))
    except Exception:  # pragma: no cover - 元数据缺失时保守留在原游标
        return sub.cursor


# ---------------------------------------------------------------------------
# 订阅生命周期
# ---------------------------------------------------------------------------

def create_subscription(db: Session, user: User, source_id: str, *, protocol: str = "snapshot",
                        color: str = "#0d9488", client=None) -> Subscription:
    client = client or InProcessSourceClient()
    # 校验源存在
    try:
        snap_meta = client.snapshot(source_id)
    except SourceError as exc:
        raise SubscriptionError(exc.status_code, exc.error, exc.message) from exc
    existing = db.scalar(
        select(Subscription).where(
            Subscription.owner_id == user.id, Subscription.source_id == source_id
        )
    )
    if existing is not None:
        if existing.is_active:
            raise SubscriptionError(409, "ALREADY_SUBSCRIBED", f"已订阅源 {source_id}")
        # 之前取消过：重新激活（新建镜像日历、代数+1、完整同步；旧备注按源号挂回）
        return resubscribe(db, user, existing.id, client=client, page_size=200)

    source_name = snap_meta.get("source_name", source_id)
    mirror_cal = Calendar(
        owner_id=user.id,
        name=f"订阅：{source_name}",
        color=color,
        kind="mirror",
    )
    db.add(mirror_cal)
    db.flush()
    sub = Subscription(
        owner_id=user.id,
        source_id=source_id,
        source_name=source_name,
        calendar_id=mirror_cal.id,
        protocol=protocol if protocol in ("snapshot", "incremental") else "snapshot",
        color=color,
        is_active=True,
        generation=1,
        cursor=0,
        snapshot_id=0,
    )
    db.add(sub)
    db.commit()
    db.refresh(sub)

    # 首次同步（两协议都从完整清单开始，锚定游标）
    if sub.protocol == "incremental":
        sync_snapshot(db, sub, client, expected_generation=sub.generation, page_size=200)
        sub.cursor = _latest_committed_seq(sub, client)
        sub.last_sync_mode = "initial-snapshot"
        db.commit()
    else:
        sync_snapshot(db, sub, client, expected_generation=sub.generation, page_size=200)
    db.refresh(sub)
    return sub


def cancel_subscription(db: Session, user: User, subscription_id: int) -> dict[str, Any]:
    """取消订阅：移除可见镜像（删镜像日历及其事件），**保留**私密备注并转 orphaned。

    递增 generation 使在途旧批次写入失效（后台旧批次不得重新挂回）。
    """
    sub = get_owned_subscription(db, user, subscription_id)
    if not sub.is_active:
        raise SubscriptionError(409, "SUBSCRIPTION_INACTIVE", "订阅已取消")
    # 备注：仍挂着的（attached）转 orphaned（失去来源），保留内容
    annots = db.scalars(
        select(MirrorAnnotation).where(
            MirrorAnnotation.owner_id == user.id,
            MirrorAnnotation.source_id == sub.source_id,
        )
    ).all()
    orphaned = 0
    for a in annots:
        if a.status != "orphaned":
            a.status = "orphaned"
            orphaned += 1
    # 先代数 +1 作废在途批次，再删可见镜像
    sub.generation += 1
    sub.is_active = False
    cal = db.get(Calendar, sub.calendar_id) if sub.calendar_id else None
    removed_mirrors = len(mirror_events(db, sub))
    if cal is not None:
        db.delete(cal)  # 级联删除该镜像日历下的镜像事件
    sub.calendar_id = None
    db.commit()
    return {
        "subscription_id": sub.id,
        "generation": sub.generation,
        "removed_mirrors": removed_mirrors,
        "orphaned_notes": orphaned,
        "retained_notes": len(annots),
    }


def resubscribe(db: Session, user: User, subscription_id: int, *, client=None, page_size: int = 200) -> Subscription:
    """重新激活原订阅：新建镜像日历、代数 +1、重新完整同步，保留旧备注（同源事件号会挂回）。"""
    client = client or InProcessSourceClient()
    sub = get_owned_subscription(db, user, subscription_id)
    if sub.is_active:
        raise SubscriptionError(409, "SUBSCRIPTION_ACTIVE", "订阅仍在生效中")
    sub.is_active = True
    sub.generation += 1
    mirror_cal = Calendar(
        owner_id=user.id, name=f"订阅：{sub.source_name}", color=sub.color, kind="mirror"
    )
    db.add(mirror_cal)
    db.flush()
    sub.calendar_id = mirror_cal.id
    sub.cursor = 0
    db.commit()
    db.refresh(sub)
    sync_snapshot(db, sub, client, expected_generation=sub.generation, page_size=page_size)
    if sub.protocol == "incremental":
        sub.cursor = _latest_committed_seq(sub, client)
        db.commit()
    db.refresh(sub)
    return sub


def full_rebuild(db: Session, user: User, subscription_id: int, *, client=None, page_size: int = 200) -> dict[str, Any]:
    """强制完整重建：清空镜像事件后按完整清单重灌（保留备注，即会按源号挂回）。

    递增代数（作废在途旧批次），再提交新快照。用于游标过期后的安全重建。
    """
    client = client or InProcessSourceClient()
    sub = get_owned_subscription(db, user, subscription_id)
    if not sub.is_active:
        raise SubscriptionError(409, "SUBSCRIPTION_INACTIVE", "订阅已取消，无法重建")
    sub.generation += 1
    gen = sub.generation
    # 清空现有镜像（备注保留为 orphaned，重建后按源号挂回）
    for ev in mirror_events(db, sub):
        if _remove_mirror(db, sub, ev.source_event_no):
            pass
    db.commit()
    r = sync_snapshot(db, sub, client, expected_generation=gen, page_size=page_size)
    if sub.protocol == "incremental":
        sub.cursor = _latest_committed_seq(sub, client)
        db.commit()
    r["generation"] = gen
    r["rebuilt"] = True
    return r


# ---------------------------------------------------------------------------
# 备注（本地私密）
# ---------------------------------------------------------------------------

def upsert_annotation(db: Session, user: User, source_id: str, source_event_no: int,
                      *, color: str | None = None, note: str | None = None,
                      clear: bool = False) -> MirrorAnnotation:
    """登记/更新源事件的本地颜色与私密备注（用户私有，不进源）。

    备注键 = (owner, source_id, source_event_no)，不绑定镜像行是否存活；源删除
    后仍保留（orphaned）。源内事件号不复用，故不会误挂到后来的同名事件。
    """
    annot = db.scalar(
        select(MirrorAnnotation).where(
            MirrorAnnotation.owner_id == user.id,
            MirrorAnnotation.source_id == source_id,
            MirrorAnnotation.source_event_no == source_event_no,
        )
    )
    # 判定当前是否仍挂在存活镜像上
    status = "orphaned"
    last_title = None
    last_start = None
    last_end = None
    ev = db.scalar(
        select(Event).where(
            Event.source_id == source_id,
            Event.source_event_no == source_event_no,
            Event.origin == "mirror",
        )
    )
    if ev is not None:
        status = "attached"
        last_title, last_start, last_end = ev.title, ev.start_utc_min, ev.end_utc_min

    if clear:
        if annot is not None:
            db.delete(annot)
            db.commit()
        return None
    if annot is None:
        annot = MirrorAnnotation(
            owner_id=user.id,
            source_id=source_id,
            source_event_no=source_event_no,
            color=None,
            note="",
            status=status,
        )
        db.add(annot)
    if color is not None:
        annot.color = color
    if note is not None:
        annot.note = note
    annot.status = status
    if last_title is not None:
        annot.last_title, annot.last_start_utc_min, annot.last_end_utc_min = last_title, last_start, last_end
    db.commit()
    db.refresh(annot)
    return annot


def list_annotations(db: Session, user: User, *, status: str | None = None,
                     source_id: str | None = None) -> list[MirrorAnnotation]:
    stmt = select(MirrorAnnotation).where(MirrorAnnotation.owner_id == user.id)
    if status is not None:
        stmt = stmt.where(MirrorAnnotation.status == status)
    if source_id is not None:
        stmt = stmt.where(MirrorAnnotation.source_id == source_id)
    return list(db.scalars(stmt.order_by(MirrorAnnotation.id)).all())
