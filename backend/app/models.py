"""ORM 模型：本地虚构账号、会话、日历、事件、幂等操作记录。"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_uid() -> str:
    return uuid.uuid4().hex


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(256), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    calendars: Mapped[list["Calendar"]] = relationship(
        back_populates="owner", cascade="all, delete-orphan"
    )


class SessionToken(Base):
    __tablename__ = "sessions"

    token: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)


class Calendar(Base):
    __tablename__ = "calendars"
    __table_args__ = (UniqueConstraint("owner_id", "name", name="uq_calendar_owner_name"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    color: Mapped[str] = mapped_column(String(16), default="#4f6ef7", nullable=False)
    is_visible: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # local（用户自建、可编辑）/ mirror（订阅只读镜像容器）
    kind: Mapped[str] = mapped_column(String(8), default="local", nullable=False, server_default="local")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    owner: Mapped[User] = relationship(back_populates="calendars")
    events: Mapped[list["Event"]] = relationship(
        back_populates="calendar", cascade="all, delete-orphan"
    )


class Event(Base):
    """单次会议。时间以 UTC 整数分钟存储；区间左闭右开且 end > start。

    既承载本地可编辑事件（``origin="local"``），也承载只读订阅镜像
    （``origin="mirror"``）。镜像事件键 = ``(subscription_id, source_event_no)``：
    ``source_id`` 记源身份、``source_event_no`` 是源内单调不复用的事件号。
    镜像只读：用户不能直接编辑，但可登记本地颜色/私密备注（见
    :class:`MirrorAnnotation`），注释与镜像生命周期解耦。
    """

    __tablename__ = "events"
    __table_args__ = (
        CheckConstraint("end_utc_min > start_utc_min", name="ck_event_end_after_start"),
        CheckConstraint("origin IN ('local','mirror')", name="ck_event_origin"),
        UniqueConstraint(
            "subscription_id", "source_event_no", name="uq_event_mirror_key"
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    uid: Mapped[str] = mapped_column(String(32), unique=True, index=True, nullable=False, default=new_uid)
    calendar_id: Mapped[int] = mapped_column(
        ForeignKey("calendars.id", ondelete="CASCADE"), index=True, nullable=False
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    # 创建时作者使用的虚构时区（仅用于详情回显与创作语境；投影随显示区改变）
    created_zone_id: Mapped[str] = mapped_column(String(64), nullable=False)
    start_utc_min: Mapped[int] = mapped_column(BigInteger, nullable=False)
    end_utc_min: Mapped[int] = mapped_column(BigInteger, nullable=False)
    duration_min: Mapped[int] = mapped_column(BigInteger, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    # 种子数据的确定性键（普通用户事件为空），保证 seed 幂等
    seed_key: Mapped[str | None] = mapped_column(String(80), unique=True, nullable=True)
    # ---- 订阅镜像字段（本地事件为空/默认）----
    origin: Mapped[str] = mapped_column(String(8), default="local", nullable=False, server_default="local")
    subscription_id: Mapped[int | None] = mapped_column(
        ForeignKey("subscriptions.id", ondelete="CASCADE"), index=True, nullable=True
    )
    source_id: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    source_event_no: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # 镜像同步状态：active（源存活）/ deleted（源已删除，墓碑移除可见镜像）
    mirror_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # 源侧单调修订（用于「旧修订不得覆盖新修订」的比对；镜像 revision 同源）
    source_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    calendar: Mapped[Calendar] = relationship(back_populates="events")


class Subscription(Base):
    """一条只读日历订阅 → 一个用户可见的镜像日历。

    每次（重新）订阅/完整重建都递增 ``generation``：后台旧批次的写入必须携带
    当前代数，代数不符一律丢弃，保证「取消订阅后后台旧批次不得重新挂回」，
    以及「重建中取消」不会留下半套镜像。
    """

    __tablename__ = "subscriptions"
    __table_args__ = (UniqueConstraint("owner_id", "source_id", name="uq_subscription_owner_source"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    source_id: Mapped[str] = mapped_column(String(64), nullable=False)
    source_name: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    # 镜像事件落在这个（只读）日历里；取消订阅时一并移除可见镜像
    calendar_id: Mapped[int | None] = mapped_column(
        ForeignKey("calendars.id", ondelete="SET NULL"), index=True, nullable=True
    )
    protocol: Mapped[str] = mapped_column(String(16), default="snapshot", nullable=False)  # snapshot | incremental
    color: Mapped[str] = mapped_column(String(16), default="#0d9488", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    generation: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    # 增量协议维护的连续进度：已消费到的连续源序号（不含），以及锚定快照号
    cursor: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    snapshot_id: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    # 最近一次成功同步的对账摘要
    listing_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_sync_mode: Mapped[str | None] = mapped_column(String(16), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    owner: Mapped[User] = relationship()
    calendar: Mapped[Calendar | None] = relationship()


class MirrorAnnotation(Base):
    """源事件的本地私密备注 + 本地颜色（用户私有，不与源同步）。

    键 = ``(owner_id, source_id, source_event_no)``，**不绑定镜像事件行的存在**：
    源删除事件后，镜像行移除，但备注保留（``status`` 转为 ``orphaned``），
    并记录删除时的标题/UTC 供用户处理。事件号在源内不可复用，所以后来即使
    出现同名事件也**不会**自动把这条备注挂上去。

    取消订阅只移除可见镜像，但保留已登记的私密备注（同样转为 orphaned），
    以便用户日后重新订阅或去向处理。
    """

    __tablename__ = "mirror_annotations"
    __table_args__ = (
        UniqueConstraint("owner_id", "source_id", "source_event_no", name="uq_annotation_key"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    source_id: Mapped[str] = mapped_column(String(64), nullable=False)
    source_event_no: Mapped[int] = mapped_column(BigInteger, nullable=False)
    color: Mapped[str | None] = mapped_column(String(16), nullable=True)
    note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    # attached（镜像存活，备注归属该可见事件）/ orphaned（源删除或退订后失去来源）
    status: Mapped[str] = mapped_column(String(16), default="attached", nullable=False)
    last_title: Mapped[str | None] = mapped_column(String(200), nullable=True)
    last_start_utc_min: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    last_end_utc_min: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )


class OperationRecord(Base):
    """幂等操作记录：同一 operation_id 的重试返回首次结果；响应未知时可按号查询。"""

    __tablename__ = "operations"

    operation_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status_code: Mapped[int] = mapped_column(Integer, nullable=False)
    response_json: Mapped[str] = mapped_column(Text, nullable=False)  # JSON 字符串
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
