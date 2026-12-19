from __future__ import annotations

from datetime import datetime, timezone
from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class AdminUser(Base):
    __tablename__ = "admin_users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(24), default="admin", nullable=False)  # admin | reseller
    allowed_group: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    allowed_inbound_ids: Mapped[str] = mapped_column(Text, default="[]", nullable=False)  # JSON list of ints; empty = all
    can_create_clients: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    can_renew_clients: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    can_change_plan: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    can_delete_transactions: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class GroupRule(Base):
    __tablename__ = "groups"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    match_type: Mapped[str] = mapped_column(String(16), default="prefix", nullable=False)  # prefix | suffix | regex
    pattern: Mapped[str] = mapped_column(String(128), nullable=False)
    priority: Mapped[int] = mapped_column(Integer, default=100, nullable=False)
    is_free: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    plans: Mapped[list["Plan"]] = relationship("Plan", back_populates="group", cascade="all, delete-orphan")


class Plan(Base):
    __tablename__ = "plans"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    duration_days: Mapped[int] = mapped_column(Integer, default=30, nullable=False)
    traffic_gb: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)  # 0 means unlimited
    price: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    currency: Mapped[str] = mapped_column(String(24), default="تومان", nullable=False)
    group_id: Mapped[int | None] = mapped_column(ForeignKey("groups.id", ondelete="SET NULL"), nullable=True, index=True)
    reset_traffic_on_renew: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    tolerance_days: Mapped[int] = mapped_column(Integer, default=2, nullable=False)
    tolerance_gb: Mapped[float] = mapped_column(Float, default=1.0, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    group: Mapped["GroupRule | None"] = relationship("GroupRule", back_populates="plans")


class ClientSnapshot(Base):
    __tablename__ = "client_snapshots"
    __table_args__ = (
        UniqueConstraint("inbound_id", "client_uuid", name="uq_snapshot_inbound_client"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    client_uuid: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    inbound_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    inbound_remark: Mapped[str] = mapped_column(String(128), default="", nullable=False)
    email: Mapped[str] = mapped_column(String(192), nullable=False, index=True)
    group_name: Mapped[str] = mapped_column(String(64), default="Ungrouped", nullable=False, index=True)
    native_group: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    expiry_time_ms: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    total_bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    used_bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    up_bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    down_bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    enable: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    comment: Mapped[str] = mapped_column(Text, default="", nullable=False)
    raw_client_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    last_synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class Transaction(Base):
    __tablename__ = "transactions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    client_uuid: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    inbound_id: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    email: Mapped[str] = mapped_column(String(192), nullable=False, index=True)
    group_name: Mapped[str] = mapped_column(String(64), default="Ungrouped", nullable=False, index=True)
    plan_id: Mapped[int | None] = mapped_column(ForeignKey("plans.id", ondelete="SET NULL"), nullable=True)
    plan_name: Mapped[str] = mapped_column(String(128), default="", nullable=False)

    # source: billing_panel | auto_sync | manual
    source: Mapped[str] = mapped_column(String(24), default="billing_panel", nullable=False, index=True)
    # event_type: new_client | renewal | traffic_reset | topup
    event_type: Mapped[str] = mapped_column(String(24), default="renewal", nullable=False, index=True)

    delta_days: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    delta_gb: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    target_total_gb: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    amount: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    currency: Mapped[str] = mapped_column(String(24), default="تومان", nullable=False)

    # payment_status: paid | unpaid | free
    payment_status: Mapped[str] = mapped_column(String(16), default="paid", nullable=False, index=True)
    # review_status: confirmed | pending_review | rejected
    review_status: Mapped[str] = mapped_column(String(24), default="confirmed", nullable=False, index=True)

    note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    auto_disable_if_unpaid: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    auto_disable_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    auto_disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Settlement(Base):
    __tablename__ = "settlements"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    group_name: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    amount: Mapped[float] = mapped_column(Float, nullable=False)
    currency: Mapped[str] = mapped_column(String(24), default="تومان", nullable=False)
    note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    settled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)


class SyncLog(Base):
    __tablename__ = "sync_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="success", nullable=False)  # success | error | baseline
    clients_scanned: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    events_detected: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    pending_created: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error_message: Mapped[str] = mapped_column(Text, default="", nullable=False)


class RuntimeSetting(Base):
    __tablename__ = "runtime_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
