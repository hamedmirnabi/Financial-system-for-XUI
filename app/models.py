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
    wallet_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    wallet_balance: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    credit_limit: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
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


PLAN_CATEGORIES: list[tuple[str, str]] = [
    ("unlimited", "نامحدود"),
    ("1m", "یک ماهه"),
    ("2m", "دو ماهه"),
    ("3m", "سه ماهه"),
    ("6m", "شش ماهه"),
    ("1y", "یک ساله"),
]
PLAN_CATEGORY_LABELS: dict[str, str] = dict(PLAN_CATEGORIES)


def infer_plan_category(duration_days: int, traffic_gb: float, explicit: str = "") -> str:
    exp = (explicit or "").strip().lower()
    if exp in PLAN_CATEGORY_LABELS:
        return exp
    if float(traffic_gb or 0) <= 0 or int(duration_days or 0) <= 0:
        return "unlimited"
    d = int(duration_days)
    if d >= 300:
        return "1y"
    if d >= 150:
        return "6m"
    if d >= 75:
        return "3m"
    if d >= 45:
        return "2m"
    return "1m"


SERVICE_MODES: list[tuple[str, str]] = [
    ("social", "شبکه‌های اجتماعی"),
    ("ai", "هوش مصنوعی"),
    ("both", "هر دو (اجتماعی + هوش مصنوعی)"),
]
SERVICE_MODE_LABELS: dict[str, str] = dict(SERVICE_MODES)
SERVICE_MODE_ICONS: dict[str, str] = {
    "social": "📱",
    "ai": "🤖",
    "both": "✨",
}


class Plan(Base):
    __tablename__ = "plans"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    category: Mapped[str] = mapped_column(String(32), default="", nullable=False, index=True)
    duration_days: Mapped[int] = mapped_column(Integer, default=30, nullable=False)
    traffic_gb: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)  # 0 means unlimited
    price: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    currency: Mapped[str] = mapped_column(String(24), default="تومان", nullable=False)
    group_id: Mapped[int | None] = mapped_column(ForeignKey("groups.id", ondelete="SET NULL"), nullable=True, index=True)
    location_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)  # None = all countries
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
    node_id: Mapped[int] = mapped_column(Integer, default=1, nullable=False, index=True)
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
    portal_token: Mapped[str] = mapped_column(String(64), default="", nullable=False, index=True)
    tg_chat_id: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    last_low_traffic_alert_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_expiry_alert_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    last_synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class Transaction(Base):
    __tablename__ = "transactions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    node_id: Mapped[int] = mapped_column(Integer, default=1, nullable=False, index=True)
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
    discount_code: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    discount_amount: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    due_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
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


class Expense(Base):
    __tablename__ = "expenses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(128), nullable=False)
    # category: server | iran_relay | domain | ads | other
    category: Mapped[str] = mapped_column(String(32), default="server", nullable=False, index=True)
    amount: Mapped[float] = mapped_column(Float, nullable=False)
    currency: Mapped[str] = mapped_column(String(24), default="تومان", nullable=False)
    # billing_cycle: monthly | one_time
    billing_cycle: Mapped[str] = mapped_column(String(24), default="monthly", nullable=False)
    incurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class WalletTransaction(Base):
    __tablename__ = "wallet_transactions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("admin_users.id", ondelete="CASCADE"), nullable=False, index=True)
    amount: Mapped[float] = mapped_column(Float, nullable=False)  # + topup, - charge
    balance_after: Mapped[float] = mapped_column(Float, nullable=False)
    # tx_type: topup | charge | refund | adjustment
    tx_type: Mapped[str] = mapped_column(String(24), default="topup", nullable=False, index=True)
    related_transaction_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_by: Mapped[str] = mapped_column(String(64), default="admin", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)


class DiscountCode(Base):
    __tablename__ = "discount_codes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    # discount_type: percent | fixed
    discount_type: Mapped[str] = mapped_column(String(16), default="percent", nullable=False)
    value: Mapped[float] = mapped_column(Float, nullable=False)
    max_uses: Mapped[int] = mapped_column(Integer, default=0, nullable=False)  # 0 = unlimited
    used_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    group_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class ReferralRecord(Base):
    __tablename__ = "referrals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    referrer_email: Mapped[str] = mapped_column(String(192), nullable=False, index=True)
    referee_email: Mapped[str] = mapped_column(String(192), nullable=False, index=True)
    reward_days: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    reward_gb: Mapped[float] = mapped_column(Float, default=2.0, nullable=False)
    applied: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    actor_username: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    actor_role: Mapped[str] = mapped_column(String(24), default="admin", nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    target_type: Mapped[str] = mapped_column(String(32), default="", nullable=False)
    target_id: Mapped[str] = mapped_column(String(128), default="", nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    details_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    ip_address: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)


class ClientUsageDaily(Base):
    __tablename__ = "client_usage_daily"
    __table_args__ = (
        UniqueConstraint("email", "date_str", name="uq_usage_email_date"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String(192), nullable=False, index=True)
    date_str: Mapped[str] = mapped_column(String(16), nullable=False, index=True)  # YYYY-MM-DD
    used_bytes_delta: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    distinct_ips_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    ips_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class XuiNode(Base):
    __tablename__ = "xui_nodes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    base_url: Mapped[str] = mapped_column(String(255), nullable=False)
    sub_base_url: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    username: Mapped[str] = mapped_column(String(128), default="", nullable=False)
    password: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    api_token: Mapped[str] = mapped_column(Text, default="", nullable=False)
    verify_ssl: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    last_cpu_percent: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    last_mem_percent: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    last_client_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_status: Mapped[str] = mapped_column(String(32), default="unknown", nullable=False)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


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


class BotUser(Base):
    __tablename__ = "bot_users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tg_chat_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    username: Mapped[str] = mapped_column(String(128), default="", nullable=False)
    full_name: Mapped[str] = mapped_column(String(192), default="", nullable=False)
    used_test_account: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_blocked: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class BotSession(Base):
    __tablename__ = "bot_sessions"

    tg_chat_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    state: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    data_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class BotSalesLocation(Base):
    __tablename__ = "bot_sales_locations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    flag: Mapped[str] = mapped_column(String(16), default="🌐", nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=100, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    node_id: Mapped[int] = mapped_column(Integer, default=0, nullable=False)  # 0 = auto from sample/default

    # 3x-ui sample client usernames for each usage mode
    sample_social_email: Mapped[str] = mapped_column(String(192), default="", nullable=False)
    sample_ai_email: Mapped[str] = mapped_column(String(192), default="", nullable=False)
    sample_both_email: Mapped[str] = mapped_column(String(192), default="", nullable=False)

    # Resolved inbound IDs (JSON list of ints) learned from sample users
    social_inbound_ids: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    ai_inbound_ids: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    both_inbound_ids: Mapped[str] = mapped_column(Text, default="[]", nullable=False)

    # Cached metadata (JSON dict: node_id + inbound remarks per mode)
    resolved_meta_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class BotOrder(Base):
    __tablename__ = "bot_orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tg_chat_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    order_type: Mapped[str] = mapped_column(String(24), default="new", nullable=False)  # new | renew
    target_email: Mapped[str] = mapped_column(String(192), default="", nullable=False)
    location_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    location_name: Mapped[str] = mapped_column(String(96), default="", nullable=False)
    service_mode: Mapped[str] = mapped_column(String(24), default="", nullable=False)  # social | ai | both
    target_node_id: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    resolved_inbound_ids: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    plan_id: Mapped[int | None] = mapped_column(ForeignKey("plans.id", ondelete="SET NULL"), nullable=True)
    plan_name: Mapped[str] = mapped_column(String(128), default="", nullable=False)
    base_amount: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    discount_code: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    discount_amount: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    final_amount: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    # status: awaiting_receipt | pending_approval | approved | rejected
    status: Mapped[str] = mapped_column(String(32), default="awaiting_receipt", nullable=False, index=True)
    receipt_file_id: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    receipt_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    admin_note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_email: Mapped[str] = mapped_column(String(192), default="", nullable=False)
    transaction_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class NodeMetricSample(Base):
    __tablename__ = "node_metric_samples"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    node_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    is_online: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    # CPU & Load Average
    cpu_percent: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    cpu_cores: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    cpu_speed_mhz: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    load_1: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    load_5: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    load_15: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)

    # Memory, Swap & Disk
    mem_percent: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    mem_used_bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    mem_total_bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    swap_percent: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    swap_used_bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    swap_total_bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    disk_percent: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    disk_used_bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    disk_total_bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)

    # Network Speed (bytes/sec) & Cumulative Traffic (bytes)
    net_up_bps: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    net_down_bps: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    net_sent_bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    net_recv_bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)

    # Connections & Active Users
    tcp_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    udp_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    online_clients: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    # Xray & Host Metadata
    xray_state: Mapped[str] = mapped_column(String(24), default="unknown", nullable=False)
    xray_version: Mapped[str] = mapped_column(String(32), default="", nullable=False)
    xray_error: Mapped[str] = mapped_column(Text, default="", nullable=False)
    uptime_seconds: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    app_threads: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    app_mem_bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    public_ipv4: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    public_ipv6: Mapped[str] = mapped_column(String(128), default="", nullable=False)

    # 3x-ui Node API Telemetry
    api_latency_ms: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    error_message: Mapped[str] = mapped_column(Text, default="", nullable=False)


class ApiGatewayMetric(Base):
    __tablename__ = "api_gateway_metrics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    bucket_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), unique=True, nullable=False, index=True)
    total_requests: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status_2xx: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status_3xx: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status_4xx: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status_5xx: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    avg_latency_ms: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    max_latency_ms: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    p95_latency_ms: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    panel_requests: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    miniapp_requests: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    portal_requests: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    other_requests: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    top_paths_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
