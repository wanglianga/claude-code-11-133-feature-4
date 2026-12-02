"""合作方日历「本地源模拟端」——本任务随项目提供的只读订阅数据源。

设计要点（对应题目对源端的硬约束）
-----------------------------------
* **源身份 (source_id)**：一个源就是一个只读日历命名空间。订阅镜像的事件键
  = ``(source_id, source_event_no)``。``source_event_no`` 是**源内单调、
  永不复用**的事件号：即便是不同命名空间（不同 source_id）也可以出现相同的
  数字事件号，二者互不相干。
* **固定快照号 (snapshot_id)** + **完整分页清单**：每个快照是源在某一时刻的
  全量视图（只读、不可变）。清单分页返回，每页有 ``next_page`` 与
  ``has_more``，最后一页带 **明确结束标记** ``end_of_list=true`` 与
  ``snapshot_id / listing_hash``（全量内容的稳定指纹，用于对账）。分页在开始
  时**钉住快照号**：翻页期间源继续变化只会进入新快照，绝不会把前半页旧快照
  与后半页新快照混成「完整清单」。
* **连续变更日志**：源维护一份带**连续源序号 (seq=1,2,3,…)** 的变更日志，
  记录 ``upsert`` 与 ``delete``（删除以墓碑形式保留在日志中）。日志有
  **最早保留位置 (min_retained_seq=retained_from)**；客户端从 ``cursor+1``
  增量拉取，若请求的起点早于保留位置，返回 **过期 (cursor_expired)** ——
  客户端**不得自行猜后续位置**，必须改用完整清单重建。
* **事件内容**：源给出 **UTC 起止**（epoch 相对整数分钟）、标题、**单调事件
  修订 revision**（同一事件每次变更 revision 必增不减）以及删除标记。
  不提供本地时间、周期（RRULE）或邀请扩展（iCalendar ATTENDEE 等）。
* **协议冲突**：``source_event_no`` 不可复用。若 upsert 试图写入一个**已存在
  且标题不同**的同类事件号（即删除后重用同一事件号），源端报告**协议冲突**
  并拒绝，绝不静默接受把旧事件身份张冠李戴。

本模块是纯内存实现（进程内），既可作为订阅后端「源端」的权威数据，又通过
``source_api.py`` 暴露成真实的只读 HTTP 服务（``/source`` 前缀），使验证脚本
能对真实 HTTP 端发请求。完整清单对账的「实际内容字节」即直接测量分页响应的
原始字节。

使用方式
--------
* 单进程后端 & 测试：直接调用 ``SOURCE``（进程内单例）。
* 单独起源端服务：``uvicorn app.source_api:app --port 9100`` 或由主应用的
  ``/source`` 子应用提供（Docker Compose 中也作为独立服务运行）。
"""

from __future__ import annotations

import copy
import hashlib
import json
import threading
from dataclasses import dataclass, field
from typing import Any


class SourceError(Exception):
    """源端协议/参数错误基类。"""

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


class ProtocolConflict(SourceError):
    def __init__(self, source_id: str, source_event_no: int, message: str):
        super().__init__(
            409,
            "PROTOCOL_CONFLICT",
            message,
            extra={"source_id": source_id, "source_event_no": source_event_no},
        )


@dataclass(frozen=True)
class SourceEvent:
    source_event_no: int
    title: str
    start_utc_min: int
    end_utc_min: int
    revision: int
    deleted: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_event_no": self.source_event_no,
            "title": self.title,
            "start_utc_min": self.start_utc_min,
            "end_utc_min": self.end_utc_min,
            "revision": self.revision,
            "deleted": self.deleted,
        }


@dataclass
class _LogEntry:
    seq: int
    source_event_no: int
    kind: str  # "upsert" | "delete"
    snapshot_id: int
    event: SourceEvent | None  # delete 时为墓碑（deleted=True 的快照态）


@dataclass
class SourceState:
    """一个源命名空间的完整状态（可整体深拷贝成快照）。"""

    source_id: str
    name: str
    events: dict[int, SourceEvent] = field(default_factory=dict)
    log: list[_LogEntry] = field(default_factory=list)
    next_seq: int = 1
    next_event_no: int = 1
    snapshot_id: int = 0  # 每次数据变化 +1；0 表示空源初始态
    retained_from: int = 1  # 日志最早保留位置（min_retained_seq）
    _snapshot_cache: dict[int, "SnapshotBundle"] = field(default_factory=dict, repr=False)

    # ---- 快照 ----
    def snapshot_bundle(self, snapshot_id: int | None = None) -> "SnapshotBundle":
        """返回某快照号的不可变全量视图。

        * 快照号缺省取当前 ``snapshot_id``，直接由**权威当前态**
          ``self.events``（过滤墓碑）构建 —— 即使日志已被裁剪也不受影响。
        * 历史快照（分页钉住号）优先命中不可变缓存；未命中则回放变更日志
          重建。快照一经构建即缓存为不可变副本，后续源变化或日志裁剪都不会
          改变它（因此翻页期间绝不会把旧快照与后半页新快照混成一份清单）。
        """
        sid = self.snapshot_id if snapshot_id is None else snapshot_id
        if sid < 0 or sid > self.snapshot_id:
            raise SourceError(
                400,
                "BAD_SNAPSHOT",
                f"快照号 {sid} 超出范围 [0, {self.snapshot_id}]",
            )
        cached = self._snapshot_cache.get(sid)
        if cached is not None:
            return cached
        if sid == self.snapshot_id:
            events = tuple(
                sorted(
                    (ev for ev in self.events.values() if not ev.deleted),
                    key=lambda e: e.source_event_no,
                )
            )
        else:
            events = self._replay_at(sid)
        bundle = SnapshotBundle(source_id=self.source_id, snapshot_id=sid, events=events)
        self._snapshot_cache[sid] = bundle
        self._prune_snapshot_cache()
        return bundle

    def _replay_at(self, snapshot_id: int) -> tuple[SourceEvent, ...]:
        """回放变更日志到指定快照号，重建当时的存活事件集合（尽力而为）。"""
        alive: dict[int, SourceEvent] = {}
        for entry in self.log:
            if entry.snapshot_id > snapshot_id:
                break
            if entry.kind == "upsert" and entry.event is not None:
                alive[entry.source_event_no] = entry.event
            elif entry.kind == "delete":
                alive.pop(entry.source_event_no, None)
        return tuple(sorted(alive.values(), key=lambda e: e.source_event_no))

    def _prune_snapshot_cache(self) -> None:  # pragma: no cover - 简单上限
        # 保留最近 64 个快照副本即可覆盖任意正常分页窗口；被裁掉的当前快照
        # 仍可由权威当前态 ``self.events`` 重建。
        if len(self._snapshot_cache) > 64:
            for old in sorted(self._snapshot_cache)[:-48]:
                self._snapshot_cache.pop(old, None)

    # ---- 变更 ----
    def _bump(self) -> None:
        self.snapshot_id += 1

    def _emit(self, source_event_no: int, kind: str, event: SourceEvent | None) -> None:
        entry = _LogEntry(
            seq=self.next_seq,
            source_event_no=source_event_no,
            kind=kind,
            snapshot_id=self.snapshot_id,
            event=event,
        )
        self.log.append(entry)
        self.next_seq += 1

    def upsert(
        self,
        source_event_no: int | None,
        title: str,
        start_utc_min: int,
        end_utc_min: int,
        *,
        revision: int | None = None,
        allow_reuse: bool = False,
    ) -> SourceEvent:
        """写入/更新一条源事件。

        * ``source_event_no=None`` 时分配一个新号（源内单调递增）。
        * 更新已有事件：``revision`` 若给出必须 **严格大于** 当前修订（单调）。
        * 事件号不可复用：若该号曾存在（即便已删除），除非显式 ``allow_reuse``
          否则报告 ``PROTOCOL_CONFLICT``。
        """
        if end_utc_min <= start_utc_min:
            raise SourceError(422, "INVALID_INTERVAL", "源事件终点必须严格晚于起点（UTC 整数分钟）")
        if source_event_no is None:
            source_event_no = self.next_event_no
        # 非负整数校验
        if not isinstance(source_event_no, int) or source_event_no <= 0:
            raise SourceError(400, "BAD_EVENT_NO", "source_event_no 必须是正整数")

        existing = self.events.get(source_event_no)
        ever_existed = existing is not None or any(
            e.source_event_no == source_event_no for e in self.log
        )
        if existing is not None and not existing.deleted:
            # 更新存活事件：revision 单调
            cur = existing.revision
            new_rev = revision if revision is not None else cur + 1
            if new_rev <= cur:
                raise SourceError(
                    409,
                    "REVISION_NOT_MONOTONIC",
                    f"事件 {source_event_no} 的新修订 {new_rev} 必须严格大于当前修订 {cur}",
                )
        else:
            if ever_existed and not allow_reuse:
                # 删除后重用同一事件号 -> 协议冲突（标题不同即张冠李戴）
                old_title = existing.title if existing is not None else self._title_from_log(source_event_no)
                raise ProtocolConflict(
                    self.source_id,
                    source_event_no,
                    f"事件号 {source_event_no} 已被使用过（原标题「{old_title}」），源事件号不允许复用",
                )
            new_rev = revision if revision is not None else 1
            if new_rev <= 0:
                raise SourceError(400, "BAD_REVISION", "新事件的 revision 必须为正整数")

        ev = SourceEvent(
            source_event_no=source_event_no,
            title=title,
            start_utc_min=start_utc_min,
            end_utc_min=end_utc_min,
            revision=new_rev,
            deleted=False,
        )
        self.events[source_event_no] = ev
        self.next_event_no = max(self.next_event_no, source_event_no + 1)
        self._bump()
        self._emit(source_event_no, "upsert", ev)
        return ev

    def delete(self, source_event_no: int) -> SourceEvent:
        existing = self.events.get(source_event_no)
        if existing is None or existing.deleted:
            raise SourceError(404, "SOURCE_EVENT_NOT_FOUND", f"源事件 {source_event_no} 不存在或已删除")
        tomb = SourceEvent(
            source_event_no=source_event_no,
            title=existing.title,
            start_utc_min=existing.start_utc_min,
            end_utc_min=existing.end_utc_min,
            revision=existing.revision + 1,
            deleted=True,
        )
        self.events[source_event_no] = tomb
        self._bump()
        self._emit(source_event_no, "delete", tomb)
        return tomb

    def _title_from_log(self, source_event_no: int) -> str:
        for entry in reversed(self.log):
            if entry.source_event_no == source_event_no and entry.event is not None:
                return entry.event.title
        return "?"

    # ---- 保留位/过期（强制游标过期用）----
    def trim_log(self, keep_from_seq: int) -> None:
        """把日志最早保留位置推进到 ``keep_from_seq``（丢弃更早的条目）。

        之后客户端若携带 ``cursor < keep_from_seq-1`` 的增量游标来拉取，源端将
        返回 ``cursor_expired``，客户端必须改用完整清单重建。
        """
        if keep_from_seq < 1:
            keep_from_seq = 1
        self.log = [e for e in self.log if e.seq >= keep_from_seq]
        self.retained_from = keep_from_seq

    def change_feed(self, since_exclusive: int, limit: int = 100) -> dict[str, Any]:
        """从 ``since_exclusive``(不含) 之后按连续序号返回变更。

        * ``since_exclusive`` 必须 >= ``retained_from - 1``；否则 ``cursor_expired``。
        * 返回 ``changes``（按 seq 升序）、``next_cursor``、``latest_seq``、
          ``retained_from``、``has_more``。
        """
        if since_exclusive < self.retained_from - 1:
            raise SourceError(
                410,
                "CURSOR_EXPIRED",
                f"增量游标 {since_exclusive} 早于最早保留位置 {self.retained_from}"
                "（已过期）；客户端不得自行猜后续位置，必须改用完整清单重建",
                extra={
                    "source_id": self.source_id,
                    "cursor": since_exclusive,
                    "retained_from": self.retained_from,
                    "latest_seq": self.next_seq - 1,
                },
            )
        if since_exclusive < 0:
            raise SourceError(400, "BAD_CURSOR", "增量游标必须 >= 0")
        pending = [e for e in self.log if e.seq > since_exclusive]
        batch = pending[:limit]
        has_more = len(pending) > len(batch)
        last = batch[-1].seq if batch else since_exclusive
        return {
            "source_id": self.source_id,
            "cursor": since_exclusive,
            "retained_from": self.retained_from,
            "latest_seq": self.next_seq - 1,
            "has_more": has_more,
            "next_cursor": last,
            "changes": [self._entry_dict(e) for e in batch],
        }

    def _entry_dict(self, entry: _LogEntry) -> dict[str, Any]:
        ev = entry.event
        base = {
            "seq": entry.seq,
            "kind": entry.kind,
            "snapshot_id": entry.snapshot_id,
            "source_event_no": entry.source_event_no,
        }
        if ev is not None:
            base.update(
                title=ev.title,
                start_utc_min=ev.start_utc_min,
                end_utc_min=ev.end_utc_min,
                revision=ev.revision,
                deleted=ev.deleted,
            )
        return base


@dataclass(frozen=True)
class SnapshotBundle:
    source_id: str
    snapshot_id: int
    events: tuple[SourceEvent, ...]

    def listing_hash(self) -> str:
        raw = json.dumps(
            [e.to_dict() for e in self.events],
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def total(self) -> int:
        return len(self.events)


class SourceStore:
    """多源注册表 + 线程安全门面；进程内单例 ``SOURCE``。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._sources: dict[str, SourceState] = {}

    # ---- 源管理 ----
    def create_source(self, source_id: str, name: str) -> SourceState:
        with self._lock:
            if source_id in self._sources:
                raise SourceError(409, "SOURCE_EXISTS", f"源 {source_id} 已存在")
            st = SourceState(source_id=source_id, name=name)
            self._sources[source_id] = st
            return st

    def get_or_create(self, source_id: str, name: str) -> SourceState:
        with self._lock:
            st = self._sources.get(source_id)
            if st is None:
                st = SourceState(source_id=source_id, name=name)
                self._sources[source_id] = st
            return st

    def list_sources(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                {
                    "source_id": st.source_id,
                    "name": st.name,
                    "snapshot_id": st.snapshot_id,
                    "event_count": sum(1 for e in st.events.values() if not e.deleted),
                    "latest_seq": st.next_seq - 1,
                    "retained_from": st.retained_from,
                }
                for st in self._sources.values()
            ]

    def get(self, source_id: str) -> SourceState:
        with self._lock:
            st = self._sources.get(source_id)
            if st is None:
                raise SourceError(404, "SOURCE_NOT_FOUND", f"源 {source_id} 不存在")
            return st

    # ---- 写操作（仅开发/验证/测试使用；镜像订阅侧只读拉取）----
    def upsert(self, source_id: str, *args: Any, **kwargs: Any) -> SourceEvent:
        with self._lock:
            return self.get(source_id).upsert(*args, **kwargs)

    def delete(self, source_id: str, source_event_no: int) -> SourceEvent:
        with self._lock:
            return self.get(source_id).delete(source_event_no)

    def trim(self, source_id: str, keep_from_seq: int) -> None:
        with self._lock:
            self.get(source_id).trim_log(keep_from_seq)

    # ---- 读操作 ----
    def snapshot_bundle(self, source_id: str, snapshot_id: int | None = None) -> SnapshotBundle:
        with self._lock:
            return self.get(source_id).snapshot_bundle(snapshot_id)

    def listing_page(
        self, source_id: str, snapshot_id: int | None, page: int, page_size: int
    ) -> dict[str, Any]:
        """返回某固定快照的一页全量清单（钉住快照号，分页不混快照）。"""
        if page < 1:
            raise SourceError(400, "BAD_PAGE", "page 从 1 开始")
        page_size = max(1, min(page_size, 1000))
        with self._lock:
            st = self.get(source_id)
            bundle = st.snapshot_bundle(snapshot_id)
        total = bundle.total()
        start = (page - 1) * page_size
        events = bundle.events[start : start + page_size]
        has_more = start + page_size < total
        out = {
            "source_id": bundle.source_id,
            "source_name": st.name,
            "snapshot_id": bundle.snapshot_id,
            "page": page,
            "page_size": page_size,
            "total": total,
            "has_more": has_more,
            "next_page": page + 1 if has_more else None,
            "end_of_list": not has_more,
            "listing_hash": bundle.listing_hash(),
            "events": [e.to_dict() for e in events],
        }
        return out

    def change_feed(self, source_id: str, since_exclusive: int, limit: int = 100) -> dict[str, Any]:
        with self._lock:
            return self.get(source_id).change_feed(since_exclusive, limit)

    def latest_seq(self, source_id: str) -> int:
        with self._lock:
            return self.get(source_id).next_seq - 1

    def snapshot_id(self, source_id: str) -> int:
        with self._lock:
            return self.get(source_id).snapshot_id

    def reset(self) -> None:
        with self._lock:
            self._sources.clear()


SOURCE = SourceStore()


def export_bytes(payload: Any) -> bytes:
    """序列化为与真实源端 API 一致的紧凑 UTF-8 JSON 字节（用于内容字节测量）。"""
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
